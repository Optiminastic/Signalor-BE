"""The Plan tab, built from the brand's real Actions (.planning/specs/plan-tab.md, v1)."""

from datetime import timedelta
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, PlanDeliverable, Recommendation, UserAction
from apps.analyzer.services import plan
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

OWNER = "owner@acme.com"
St = PlanDeliverable.Status
SEED = "apps.analyzer.services.plan.seed_if_new"


def without_sow_seed(test):
    """These tests are about building the plan from Actions. A brand with no plan starts
    from the Master SOW instead (test_sow_seed.py), so seeding is switched off here."""
    patcher = mock.patch(SEED, return_value=0)
    patcher.start()
    test.addCleanup(patcher.stop)


class PlanTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.com", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://acme.com", email=OWNER, organization=self.org, status=AnalysisRun.Status.COMPLETE
        )
        self.client = APIClient()
        without_sow_seed(self)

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
        without_sow_seed(self)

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


class CreateDeliverableTests(PlanTests):
    """POST runs/s/<slug>/plan/deliverables/: Add, Import and Master SOW "Add to Forecast"."""

    def post(self, items, run=None):
        run = run or self.run
        return self.client.post(
            f"/api/analyzer/runs/s/{run.slug}/plan/deliverables/", {"deliverables": items}, format="json"
        )

    def test_added_deliverables_are_saved_and_listed(self):
        res = self.post(
            [{"title": "TECH-02 · AI crawler access audit", "pillar": "technical", "owner": "client_dev"}]
        )
        self.assertEqual(res.status_code, 201)
        created = res.json()["created"][0]
        self.assertEqual(
            (created["status"], created["actions"]), (St.READY_TO_SHARE, {"done": 0, "total": 0})
        )
        self.assertTrue(created["agency_responsibility"])
        titles = [d["title"] for d in self.get_plan()["deliverables"]]
        self.assertIn("TECH-02 · AI crawler access audit", titles)

    def test_an_imported_row_with_a_shared_date_waits_on_the_client(self):
        shared = "2026-11-20T00:00:00Z"
        res = self.post(
            [{"title": "Guest post", "pillar": "off_page", "owner": "agency", "shared_at": shared}]
        )
        row = res.json()["created"][0]
        self.assertEqual(row["status"], St.AWAITING_CLIENT)
        self.assertTrue(row["shared_at"].startswith("2026-11-20"))

    def test_a_title_already_in_the_plan_is_skipped_not_duplicated(self):
        self.post([{"title": "Write FAQ", "pillar": "content", "owner": "client_content"}])
        res = self.post(
            [
                {"title": "write faq ", "pillar": "content", "owner": "client_content"},
                {"title": "New one", "pillar": "content", "owner": "agency"},
                {"title": "New one", "pillar": "content", "owner": "agency"},
            ]
        )
        body = res.json()
        self.assertEqual([d["title"] for d in body["created"]], ["New one"])
        self.assertEqual(body["skipped"], ["write faq", "New one"])
        self.assertEqual(PlanDeliverable.objects.filter(organization=self.org).count(), 2)

    def test_invalid_rows_are_rejected(self):
        self.assertEqual(self.post([{"title": "x", "pillar": "magic", "owner": "agency"}]).status_code, 400)
        self.assertEqual(self.post([]).status_code, 400)
        too_many = [{"title": f"t{i}", "pillar": "content", "owner": "agency"} for i in range(201)]
        self.assertEqual(self.post(too_many).status_code, 400)
        self.assertFalse(PlanDeliverable.objects.exists())

    def test_a_signed_in_stranger_cannot_add_to_another_brands_plan(self):
        with signed_in("stranger@other.com"):
            res = self.post([{"title": "Sneaky", "pillar": "content", "owner": "agency"}])
        self.assertEqual(res.status_code, 404)
        self.assertFalse(PlanDeliverable.objects.exists())

    def test_added_deliverables_survive_a_reanalysis(self):
        self.post([{"title": "Hand-planned", "pillar": "schema", "owner": "client_dev"}])
        self.action("Add Organization schema")
        self.get_plan()  # re-syncs from Actions
        self.assertIn("Hand-planned", [d["title"] for d in self.get_plan()["deliverables"]])


class PillarForPromptGapTests(SimpleTestCase):
    """#11: the Plan tab files a prompt gap under Content, a third-party mention under Off-Page."""

    @staticmethod
    def _action(pillar, code):
        rec = Recommendation(pillar=pillar, finding_code=code)
        return UserAction(recommendation=rec, action_type=UserAction.ActionType.BUILD_BACKLINKS)

    def test_prompt_gap_is_content_even_for_an_old_backlinks_action(self):
        self.assertEqual(plan.pillar_for(self._action("ai_visibility", "geo_prompt_lost")), "content")

    def test_third_party_mention_is_off_page(self):
        self.assertEqual(plan.pillar_for(self._action("entity", "geo_citation_gap")), "off_page")
