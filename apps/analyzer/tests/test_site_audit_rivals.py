"""Only direct competitors become the run's competitors and leaderboard.

Run: python manage.py test apps.analyzer.tests.test_site_audit_rivals
"""

from unittest import mock

from django.test import SimpleTestCase, TestCase

from apps.analyzer.models import AnalysisRun
from apps.analyzer.site_audit import rivals, runner
from apps.analyzer.site_audit.rivals import DirectCompetitors, direct_competitors, keep_direct
from apps.analyzer.tests.test_site_audit_runner import SNAP, FakeClient
from apps.organizations.models import Organization

ASK = "apps.analyzer.site_audit.rivals.ask_structured"
JOB = {"prompts": {"result": {"brand": "Pinterest", "category": "visual discovery", "market": "US"}}}
BOARD = [
    {"name": "Pinterest", "is_you": True, "visibility": 47.5},
    {"name": "Instagram", "is_you": False, "visibility": 40},
    {"name": "Notion", "is_you": False, "visibility": 20},
]


class DirectCompetitorTests(SimpleTestCase):
    def test_keeps_only_names_the_model_marks_direct(self):
        with mock.patch(ASK, return_value=DirectCompetitors(direct=["Instagram", "Made Up Brand"])) as ask:
            direct = direct_competitors(JOB, ["Instagram", "Notion"])
        self.assertEqual(direct, {"instagram"})
        brief = ask.call_args.args[0]
        self.assertIn("Pinterest", brief)
        self.assertIn("visual discovery", brief)

    def test_unknown_when_the_call_fails_or_nothing_to_check(self):
        with mock.patch(ASK, return_value=None):
            self.assertIsNone(direct_competitors(JOB, ["Instagram"]))
        with mock.patch(ASK) as ask:
            self.assertIsNone(direct_competitors(JOB, []))
            self.assertIsNone(direct_competitors({}, ["Instagram"]))
            ask.assert_not_called()

    def test_none_direct_is_an_empty_set_not_unknown(self):
        with mock.patch(ASK, return_value=DirectCompetitors(direct=[])):
            self.assertEqual(direct_competitors(JOB, ["Notion"]), set())

    def test_keep_direct_keeps_you_and_rivals(self):
        self.assertEqual([r["name"] for r in keep_direct(BOARD, {"instagram"})], ["Pinterest", "Instagram"])
        self.assertEqual(keep_direct(BOARD, None), BOARD)
        self.assertEqual([r["name"] for r in keep_direct(BOARD, set())], ["Pinterest"])


class RunnerKeepsDirectCompetitorsTests(TestCase):
    def setUp(self):
        org = Organization.objects.create(name="Acme", owner_email="owner@acme.com")
        self.run = AnalysisRun.objects.create(
            organization=org, url="https://acme.com", email="owner@acme.com"
        )

    def _run(self, direct):
        with (
            mock.patch.object(runner.SiteAuditClient, "from_settings", return_value=FakeClient()),
            mock.patch("apps.analyzer.pipeline.answer_sentiment.classify", return_value=None),
            mock.patch.object(rivals, "ask_structured", return_value=direct),
        ):
            runner.run_site_audit_analysis(self.run.id)
        self.run.refresh_from_db()

    def test_only_direct_competitors_are_saved_and_shown(self):
        self._run(DirectCompetitors(direct=["Profound"]))
        self.assertEqual(list(self.run.competitors.values_list("name", flat=True)), ["Profound"])
        names = [r["name"] for r in self.run.site_audit["leaderboard"] if not r.get("is_you")]
        self.assertEqual(names, ["Profound"])

    def test_a_failed_check_keeps_everyone(self):
        self._run(None)
        expected = [
            r["name"] for r in SNAP["overview"]["leaderboard"] if not r.get("is_you") and r["name"] != "Acme"
        ]
        self.assertEqual(sorted(self.run.competitors.values_list("name", flat=True)), sorted(expected))
