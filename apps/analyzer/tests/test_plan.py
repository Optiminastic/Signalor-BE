"""The Plan tab, built from the brand's real Actions (.planning/specs/plan-tab.md, v1)."""

from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, PlanDeliverable, Recommendation, UserAction
from apps.analyzer.services import plan
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

OWNER = "owner@acme.com"
St = PlanDeliverable.Status


class PlanTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.com", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://acme.com", email=OWNER, organization=self.org, status=AnalysisRun.Status.COMPLETE
        )
        self.client = APIClient()

    def action(self, title, pillar="schema", status=UserAction.ActionStatus.PENDING, run=None, **extra):
        run = run or self.run
        rec = Recommendation.objects.create(
            analysis_run=run,
            pillar=pillar,
            priority="high",
            title=title,
            description="d",
            action="a",
            category=pillar,
        )
        return UserAction.objects.create(
            user_email=OWNER, analysis_run=run, recommendation=rec, action_type="add_schema",
            title=title, status=status, **extra,
        )  # fmt: skip

    def get_plan(self):
        return self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/plan/").json()

    def test_each_action_becomes_a_deliverable_with_pillar_owner_and_status(self):
        self.action("Add Organization schema", pillar="schema")
        self.action("Fix robots.txt", pillar="technical", status=UserAction.ActionStatus.IN_PROGRESS,
                    started_at=timezone.now())  # fmt: skip
        self.action("Add author bios", pillar="eeat")
        rows = {d["title"]: d for d in self.get_plan()["deliverables"]}
        self.assertEqual((rows["Add Organization schema"]["pillar"], rows["Add Organization schema"]["owner"]),
                         ("schema", "client_dev"))  # fmt: skip
        self.assertEqual(rows["Add Organization schema"]["status"], St.READY_TO_SHARE)
        self.assertEqual(rows["Fix robots.txt"]["status"], St.AWAITING_CLIENT)
        self.assertEqual((rows["Add author bios"]["pillar"], rows["Add author bios"]["owner"]),
                         ("content", "client_content"))  # fmt: skip

    def test_a_reanalysis_does_not_duplicate_deliverables(self):
        self.action("Add Organization schema")
        self.get_plan()
        newer = AnalysisRun.objects.create(url="https://acme.com", email=OWNER, organization=self.org)
        self.action("Add Organization schema", run=newer)
        body = self.get_plan()
        self.assertEqual(len(body["deliverables"]), 1)
        self.assertEqual(body["deliverables"][0]["actions"]["total"], 2)

    def test_a_verified_action_is_live(self):
        when = timezone.now() - timedelta(days=3)
        self.action("Add FAQ schema", status=UserAction.ActionStatus.VERIFIED, verified_at=when)
        row = self.get_plan()["deliverables"][0]
        self.assertEqual(row["status"], St.LIVE_TRACKING)
        self.assertIsNotNone(row["live_at"])

    def test_share_is_idempotent(self):
        self.action("Add Organization schema")
        d_id = self.get_plan()["deliverables"][0]["id"]
        url = f"/api/analyzer/runs/s/{self.run.slug}/plan/deliverables/{d_id}/share/"
        first = self.client.post(url).json()
        second = self.client.post(url).json()
        self.assertEqual(first["status"], St.AWAITING_CLIENT)
        self.assertEqual(first["shared_at"], second["shared_at"])

    def test_verify_goes_live_only_when_every_action_passes(self):
        act = self.action("Add Organization schema")
        d_id = self.get_plan()["deliverables"][0]["id"]
        url = f"/api/analyzer/runs/s/{self.run.slug}/plan/deliverables/{d_id}/verify/"

        def passes(a):
            UserAction.objects.filter(pk=a.pk).update(verified_at=timezone.now(), status="verified")
            return {"verified": True, "message": "ok"}

        with mock.patch(
            "apps.analyzer.task_verify.verify_action", return_value={"verified": False, "message": "not yet"}
        ):
            self.assertFalse(self.client.post(url).json()["verified"])
        with mock.patch("apps.analyzer.task_verify.verify_action", side_effect=passes):
            body = self.client.post(url).json()
        self.assertTrue(body["verified"])
        self.assertEqual(PlanDeliverable.objects.get(pk=d_id).status, St.LIVE_TRACKING)
        act.refresh_from_db()

    def test_impact_is_measured_on_an_analysis_14_days_after_going_live(self):
        live = timezone.now() - timedelta(days=20)
        self.action("Add FAQ schema", status=UserAction.ActionStatus.VERIFIED, verified_at=live)
        AnalysisRun.objects.filter(pk=self.run.pk).update(created_at=live - timedelta(days=1))
        later = AnalysisRun.objects.create(
            url="https://acme.com", email=OWNER, organization=self.org, status=AnalysisRun.Status.COMPLETE
        )
        AnalysisRun.objects.filter(pk=later.pk).update(created_at=live + timedelta(days=15))
        with mock.patch.object(plan, "brand_visibility", side_effect=[10.0, 14.5]):
            row = self.get_plan()["deliverables"][0]
        self.assertEqual((row["status"], row["impact_points"]), (St.IMPACT_VERIFIED, 4.5))

    def test_a_signed_in_stranger_gets_404_and_ids_are_scoped_to_the_brand(self):
        self.action("Add Organization schema")
        d_id = self.get_plan()["deliverables"][0]["id"]
        with signed_in("stranger@other.com"):
            self.assertEqual(self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/plan/").status_code, 404)
        other_org = Organization.objects.create(
            name="Other", url="https://other.com", owner_email="x@other.com"
        )
        other_run = AnalysisRun.objects.create(
            url="https://other.com", email="x@other.com", organization=other_org
        )
        res = self.client.post(f"/api/analyzer/runs/s/{other_run.slug}/plan/deliverables/{d_id}/share/")
        self.assertEqual(res.status_code, 404)


class ActionsReadyTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.com", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://acme.com", email=OWNER, organization=self.org, status=AnalysisRun.Status.COMPLETE
        )

    def test_not_ready_while_the_actions_job_is_pending_then_ready(self):
        from apps.analyzer.agent_plan import actions_ready
        from apps.analyzer.models import PipelineJob

        self.assertTrue(actions_ready(self.run))  # a run from before jobs mode
        PipelineJob.objects.create(analysis_run=self.run, kind="actions")
        self.assertFalse(actions_ready(self.run))
        self.run.actions_ready_at = timezone.now()
        self.run.save(update_fields=["actions_ready_at"])
        self.assertTrue(actions_ready(self.run))

    def test_plan_builds_the_actions_without_the_actions_page(self):
        Recommendation.objects.create(
            analysis_run=self.run, pillar="schema", priority="high", title="Add schema",
            description="d", action="a", category="schema",
        )  # fmt: skip
        body = APIClient().get(f"/api/analyzer/runs/s/{self.run.slug}/plan/").json()
        self.assertTrue(body["actions_ready"])
        self.assertEqual([d["title"] for d in body["deliverables"]], ["Add schema"])
        self.assertEqual(UserAction.objects.filter(analysis_run=self.run).count(), 1)
