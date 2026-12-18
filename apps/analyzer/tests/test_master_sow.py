"""Master SOW settings per brand, and the SOW tag on actions and drafts.

Run: python manage.py test apps.analyzer.tests.test_master_sow --settings=config.settings.test
"""

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import (
    AnalysisRun,
    BrandSow,
    ContentDraft,
    PlanDeliverable,
    PlanDeliverableAction,
    Recommendation,
    UserAction,
)
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"


class Fixture(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.example", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete", run_type="single_page"
        )
        self.client = APIClient()
        self.sow_url = f"/api/analyzer/runs/s/{self.run.slug}/plan/sow/"


class MasterSowApiTests(Fixture):
    def put(self, body, email=OWNER):
        return self.client.post(self.sow_url, {"email": email, **body}, format="json")

    def test_defaults_until_saved_then_shared_with_the_team(self):
        first = self.client.get(self.sow_url, {"email": OWNER}).json()
        self.assertEqual((first["tier"], first["edits"], first["saved"]), ("growth", {}, False))
        res = self.put({"tier": "enterprise", "edits": {"tech-01": {"qty": "500 pages", "sla": "3 days"}}})
        self.assertEqual(res.status_code, 200)
        again = self.client.get(self.sow_url, {"email": OWNER}).json()
        self.assertEqual(again["tier"], "enterprise")
        self.assertEqual(again["edits"], {"tech-01": {"qty": "500 pages", "sla": "3 days"}})
        self.assertTrue(again["saved"])
        self.assertEqual(BrandSow.objects.get().updated_by, OWNER)

    def test_a_plan_started_from_the_sow_is_not_a_saved_sheet(self):
        """Seeding the Plan creates the brand's SOW record; nobody has saved the sheet yet."""
        from apps.analyzer.services import sow_seed

        sow_seed.seed_if_new(self.run)
        self.assertTrue(BrandSow.objects.filter(organization=self.org).exists())
        body = self.client.get(self.sow_url, {"email": OWNER}).json()
        self.assertEqual((body["saved"], body["updated_at"]), (False, None))
        self.put({"tier": "starter", "edits": {}})
        self.assertTrue(self.client.get(self.sow_url, {"email": OWNER}).json()["saved"])

    def test_bad_tier_or_edits_are_refused(self):
        for body in (
            {"tier": "huge", "edits": {}},
            {"tier": "growth", "edits": {"x": {"owner": "me"}}},  # not an editable cell
            {"tier": "growth", "edits": {"x": {"qty": 5}}},  # not text
            {"tier": "growth", "edits": {"x": {"qty": "y" * 500}}},
            {"tier": "growth", "edits": ["x"]},
        ):
            self.assertEqual(self.put(body).status_code, 400, body)
        self.assertFalse(BrandSow.objects.exists())

    def test_stranger_cannot_read_or_change_it(self):
        self.assertEqual(self.client.get(self.sow_url, {"email": STRANGER}).status_code, 404)
        self.assertEqual(self.put({"tier": "starter", "edits": {}}, email=STRANGER).status_code, 404)
        self.assertFalse(BrandSow.objects.exists())


class SowTagTests(Fixture):
    def action(self, title):
        rec = Recommendation.objects.create(
            analysis_run=self.run,
            pillar="content",
            priority="high",
            title=title,
            description="d",
            action="a",
            category="content",
            xp_reward=10,
        )
        return UserAction.objects.create(
            analysis_run=self.run,
            recommendation=rec,
            title=title,
            user_email=OWNER,
            action_type="content",
            status="pending",
        )

    def link(self, action, *, deleted=False):
        d = PlanDeliverable.objects.create(
            organization=self.org,
            title="Blog sprint",
            pillar="content",
            owner="agency",
            deleted_at=timezone.now() if deleted else None,
        )
        PlanDeliverableAction.objects.create(deliverable=d, user_action=action)

    def test_actions_on_a_live_plan_deliverable_are_tagged_sow(self):
        in_plan, removed, plain = self.action("In plan"), self.action("Removed"), self.action("Plain")
        self.link(in_plan)
        self.link(removed, deleted=True)
        body = self.client.get(reverse("analyzer:agent-plan", args=[self.run.slug]), {"email": OWNER}).json()
        tags = {a["title"]: a["in_sow"] for g in body["groups"] for a in g["actions"]}
        self.assertEqual(tags, {"In plan": True, "Removed": False, "Plain": False})

    def test_drafts_for_sow_actions_are_tagged(self):
        sow_action = self.action("In plan")
        self.link(sow_action)
        ContentDraft.objects.create(
            organization=self.org, analysis_run=self.run, action=sow_action, topic="a"
        )
        ContentDraft.objects.create(organization=self.org, analysis_run=self.run, topic="b")
        res = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/content/drafts/", {"email": OWNER})
        self.assertEqual({d["topic"]: d["in_sow"] for d in res.json()["drafts"]}, {"a": True, "b": False})
