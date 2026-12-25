"""The brand owner's own competitor list: add/remove endpoints and re-analysis.

Run: python manage.py test apps.analyzer.tests.test_competitor_choices
"""

from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, Competitor, CompetitorChoice
from apps.analyzer.services import competitor_choices
from apps.analyzer.site_audit import rivals, runner
from apps.analyzer.tests.test_site_audit_runner import FakeClient
from apps.organizations.models import Organization

OWNER = "owner@acme.com"
OTHER = "stranger@evil.com"


def _as(email):
    """A verified JWT caller (never a client-supplied claim)."""
    from core.auth.jwt import VerifiedUser

    return mock.patch(
        "rest_framework.request.Request.user",
        new_callable=lambda: property(lambda _self: VerifiedUser(email=email)),
    )


class EndpointTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(organization=self.org, url="https://acme.com", email=OWNER)
        self.rival = Competitor.objects.create(
            analysis_run=self.run, name="Instagram", url="https://instagram.com"
        )
        self.api = APIClient()
        self.base = f"/api/analyzer/runs/s/{self.run.slug}/competitors/"

    def test_owner_adds_a_competitor_and_it_is_remembered(self):
        with _as(OWNER):
            res = self.api.post(self.base, {"name": "Cosmos", "url": "cosmos.so"}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["url"], "https://cosmos.so")
        choice = CompetitorChoice.objects.get(organization=self.org, key="cosmos")
        self.assertEqual(choice.choice, CompetitorChoice.Choice.ADDED)

    def test_owner_removes_a_competitor_and_it_is_remembered(self):
        with _as(OWNER):
            res = self.api.delete(f"{self.base}{self.rival.id}/")
        self.assertEqual(res.status_code, 204)
        self.assertFalse(Competitor.objects.filter(pk=self.rival.id).exists())
        self.assertEqual(
            CompetitorChoice.objects.get(organization=self.org, key="instagram").choice,
            CompetitorChoice.Choice.REMOVED,
        )

    def test_another_account_cannot_add_or_remove(self):
        with _as(OTHER):
            add = self.api.post(self.base, {"name": "Cosmos", "url": "cosmos.so"}, format="json")
            remove = self.api.delete(f"{self.base}{self.rival.id}/")
        self.assertEqual((add.status_code, remove.status_code), (404, 404))
        self.assertTrue(Competitor.objects.filter(pk=self.rival.id).exists())
        self.assertFalse(CompetitorChoice.objects.exists())

    def test_bad_input_and_duplicates_are_rejected(self):
        with _as(OWNER):
            bad = self.api.post(self.base, {"name": "Cosmos", "url": "not a url"}, format="json")
            empty = self.api.post(self.base, {"name": "", "url": "cosmos.so"}, format="json")
            dup = self.api.post(self.base, {"name": "instagram", "url": "instagram.com"}, format="json")
        self.assertEqual((bad.status_code, empty.status_code, dup.status_code), (400, 400, 409))

    def test_removed_brands_are_hidden_from_the_stored_leaderboard(self):
        self.run.site_audit = {
            "leaderboard": [
                {"name": "Acme", "is_you": True, "visibility": 50},
                {"name": "Instagram", "is_you": False, "visibility": 40},
                {"name": "Milanote", "is_you": False, "visibility": 10},
            ]
        }
        self.run.save(update_fields=["site_audit"])
        competitor_choices.record(self.org, "Instagram", "", CompetitorChoice.Choice.REMOVED)
        res = self.api.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/")
        names = [r["name"] for r in res.data["overview"]["leaderboard"]]
        self.assertNotIn("Instagram", names)
        self.assertIn("Milanote", names)


class ReanalysisKeepsChoicesTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(organization=self.org, url="https://acme.com", email=OWNER)

    def test_added_stay_and_removed_stay_out(self):
        competitor_choices.record(self.org, "Cosmos", "https://cosmos.so", CompetitorChoice.Choice.ADDED)
        competitor_choices.record(self.org, "Profound", "", CompetitorChoice.Choice.REMOVED)
        with (
            mock.patch.object(runner.SiteAuditClient, "from_settings", return_value=FakeClient()),
            mock.patch("apps.analyzer.pipeline.answer_sentiment.classify", return_value=None),
            mock.patch.object(rivals, "ask_structured", return_value=None),
        ):
            runner.run_site_audit_analysis(self.run.id)
        self.run.refresh_from_db()
        names = set(self.run.competitors.values_list("name", flat=True))
        self.assertIn("Cosmos", names)
        self.assertNotIn("Profound", names)
        board = [r["name"] for r in self.run.site_audit["leaderboard"]]
        self.assertNotIn("Profound", board)

    def test_apply_does_not_duplicate_an_added_brand_already_named(self):
        competitor_choices.record(self.org, "Otterly.AI", "https://otterly.ai", CompetitorChoice.Choice.ADDED)
        rows = competitor_choices.apply(self.org, [{"name": "OtterlyAI", "url": "", "visibility": 20}])
        self.assertEqual([r["name"] for r in rows], ["OtterlyAI"])
