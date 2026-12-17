"""A new brand's Plan starts from the 30-activity Master SOW, not from raw audit findings."""

from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, BrandSow, PlanDeliverable, Recommendation, UserAction
from apps.analyzer.services import plan, sow_seed
from apps.organizations.models import Organization

OWNER = "owner@acme.com"
P, Own = PlanDeliverable.Pillar, PlanDeliverable.Owner


class TemplateTests(SimpleTestCase):
    def test_the_template_has_the_thirty_activities(self):
        rows = sow_seed.template()
        self.assertEqual(len(rows), 30)
        self.assertEqual(len({r["id"] for r in rows}), 30)

    def test_every_activity_maps_to_a_plan_pillar_and_owner(self):
        for row in sow_seed.template():
            item = sow_seed.item_for(row)
            self.assertIn(item["pillar"], P.values, row["id"])
            self.assertIn(item["owner"], Own.values, row["id"])

    def test_the_title_carries_the_activity_id_like_add_to_forecast(self):
        first = sow_seed.template()[0]
        self.assertEqual(sow_seed.item_for(first)["title"], f"{first['id']} · {first['activity']}")

    def test_analytics_is_technical_and_local_is_off_page(self):
        by_id = {r["id"]: sow_seed.item_for(r) for r in sow_seed.template()}
        analytics = next(r for r in sow_seed.template() if r["pillar"] == "analytics")
        local = next(r for r in sow_seed.template() if r["pillar"] == "local")
        self.assertEqual(by_id[analytics["id"]]["pillar"], P.TECHNICAL)
        self.assertEqual(by_id[local["id"]]["pillar"], P.OFF_PAGE)

    def test_the_last_party_named_is_who_the_work_waits_on(self):
        self.assertEqual(sow_seed.owner_of("Agency → Client Dev"), Own.CLIENT_DEV)
        self.assertEqual(sow_seed.owner_of("Agency → Client Content"), Own.CLIENT_CONTENT)
        self.assertEqual(sow_seed.owner_of("Client Dev"), Own.CLIENT_DEV)
        self.assertEqual(sow_seed.owner_of("Agency / Brand Team"), Own.AGENCY)
        self.assertEqual(sow_seed.owner_of("Agency"), Own.AGENCY)


class SeedTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.com", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://acme.com", email=OWNER, organization=self.org, status=AnalysisRun.Status.COMPLETE
        )

    def live(self):
        return PlanDeliverable.objects.filter(organization=self.org, deleted_at__isnull=True)

    def test_a_brand_with_no_plan_gets_the_thirty_activities(self):
        self.assertEqual(sow_seed.seed_if_new(self.run), 30)
        self.assertEqual(self.live().count(), 30)
        self.assertTrue(all(d.status == PlanDeliverable.Status.READY_TO_SHARE for d in self.live()))

    def test_seeding_twice_adds_nothing(self):
        sow_seed.seed_if_new(self.run)
        self.assertEqual(sow_seed.seed_if_new(self.run), 0)
        self.assertEqual(self.live().count(), 30)

    def test_a_brand_that_already_has_a_plan_is_left_alone(self):
        PlanDeliverable.objects.create(
            organization=self.org, title="Fix robots.txt", pillar=P.TECHNICAL, owner=Own.CLIENT_DEV
        )
        self.assertEqual(sow_seed.seed_if_new(self.run), 0)
        self.assertEqual(self.live().count(), 1)

    def test_a_brand_that_deleted_its_whole_plan_is_not_reseeded(self):
        sow_seed.seed_if_new(self.run)
        PlanDeliverable.objects.filter(organization=self.org).update(deleted_at=timezone.now())
        self.assertEqual(sow_seed.seed_if_new(self.run), 0)

    def test_another_brand_is_not_affected(self):
        other = Organization.objects.create(name="Other", url="https://other.com", owner_email="o@other.com")
        sow_seed.seed_if_new(self.run)
        self.assertEqual(PlanDeliverable.objects.filter(organization=other).count(), 0)

    def test_a_run_without_a_brand_seeds_nothing(self):
        orphan = AnalysisRun.objects.create(url="https://x.com", email="x@x.com")
        self.assertEqual(sow_seed.seed_if_new(orphan), 0)


class PlanPayloadTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.com", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://acme.com", email=OWNER, organization=self.org, status=AnalysisRun.Status.COMPLETE
        )
        rec = Recommendation.objects.create(
            analysis_run=self.run, pillar="technical", priority="high", title="Missing H1 Tag",
            description="d", action="a", category="technical",
        )  # fmt: skip
        UserAction.objects.create(
            user_email=OWNER, analysis_run=self.run, recommendation=rec, action_type="add_schema",
            title="Missing H1 Tag",
        )  # fmt: skip

    def titles(self):
        return {d.title for d in PlanDeliverable.objects.filter(organization=self.org)}

    def test_a_new_brand_sees_the_sow_not_the_raw_audit_finding(self):
        sow_seed.seed_if_new(self.run)
        plan.sync_from_actions(self.run)
        titles = self.titles()
        self.assertNotIn("Missing H1 Tag", titles)
        self.assertEqual(len(titles), 30)

    def test_a_brand_without_a_sow_keeps_the_old_action_rows(self):
        PlanDeliverable.objects.create(
            organization=self.org, title="Hand planned", pillar=P.CONTENT, owner=Own.CLIENT_CONTENT
        )
        plan.sync_from_actions(self.run)
        self.assertIn("Missing H1 Tag", self.titles())

    def test_the_plan_api_seeds_on_first_open(self):
        body = APIClient().get(f"/api/analyzer/runs/s/{self.run.slug}/plan/").json()
        self.assertEqual(len(body["deliverables"]), 30)
        self.assertTrue(all(" · " in d["title"] for d in body["deliverables"]))

    def test_adding_one_sow_activity_does_not_turn_off_audit_rows(self):
        """ "Add to Forecast" titles look like seeded ones; only an actual seed counts."""
        PlanDeliverable.objects.create(
            organization=self.org,
            title="TECH-02 · AI crawler access audit",
            pillar=P.TECHNICAL,
            owner=Own.CLIENT_DEV,
        )
        self.assertFalse(sow_seed.has_sow_plan(self.org.pk))
        plan.sync_from_actions(self.run)
        self.assertIn("Missing H1 Tag", self.titles())

    def test_saving_the_master_sow_sheet_keeps_the_plan_marked_as_seeded(self):
        sow_seed.seed_if_new(self.run)
        BrandSow.objects.update_or_create(
            organization_id=self.org.pk, defaults={"tier": "starter", "edits": {}, "updated_by": OWNER}
        )
        self.assertTrue(sow_seed.has_sow_plan(self.org.pk))
