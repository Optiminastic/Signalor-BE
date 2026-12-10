"""llms.txt drafter: own pages only, links never invented, access, fact check.

Run: python manage.py test apps.analyzer.tests.test_llms_txt --settings=config.settings.test
"""

from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, PageScore
from apps.analyzer.services.llms_txt import LlmsLink, LlmsPlan, LlmsSection, site_pages
from apps.growth_agent.services.execution.safety import SafetyVerdict
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
SVC = "apps.analyzer.services.llms_txt"

PLAN = LlmsPlan(
    summary="Bandra House is a boutique hotel in Bandra, Mumbai.",
    details="It has sea-facing rooms.",
    sections=[
        LlmsSection(
            name="Rooms",
            links=[
                LlmsLink(page=1, title="Rooms", description="Sea-facing rooms and suites."),
                LlmsLink(page=1, title="Duplicate", description="Listed twice."),
                LlmsLink(page=99, title="Invented", description="Not a real page."),
            ],
        ),
        LlmsSection(name="Empty", links=[LlmsLink(page=42, title="Nope", description="")]),
    ],
)


class LlmsTxtTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="bh", url="https://www.bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url="https://www.bandra.example/", email=OWNER, status="complete"
        )
        for url in (
            "https://www.bandra.example/",
            "https://www.bandra.example/rooms?utm_source=x",
            "https://www.bandra.example/rooms/",
            "https://www.bandra.example/cart",
            "https://other.example/page",
        ):
            PageScore.objects.create(analysis_run=self.run, url=url)
        self.client = APIClient()
        self.endpoint = f"/api/analyzer/runs/s/{self.run.slug}/content/llms-txt/"

    def draft(self, email=OWNER, plan=PLAN, verdict=SafetyVerdict(True, ())):
        with (
            mock.patch(f"{SVC}.brand_facts", return_value="Bandra House has sea-facing rooms."),
            mock.patch(f"{SVC}.display_name", return_value="Bandra House"),
            mock.patch(f"{SVC}.brand_card", return_value="card"),
            mock.patch(f"{SVC}._page_text", return_value="Bandra House: boutique hotel, sea-facing rooms."),
            mock.patch(f"{SVC}.ask_structured", return_value=plan) as ask,
            mock.patch(f"{SVC}.fact_check_text", return_value=verdict),
        ):
            return self.client.post(self.endpoint, {"email": email}, format="json"), ask

    def test_uses_only_the_brands_own_clean_pages(self):
        self.assertEqual(
            site_pages(self.run), ["https://www.bandra.example/", "https://www.bandra.example/rooms"]
        )

    def test_writes_the_file_with_real_links_only(self):
        res, _ = self.draft()
        self.assertEqual(res.status_code, 200)
        content = res.json()["content"]
        self.assertTrue(content.startswith("# Bandra House\n\n> Bandra House is a boutique hotel"))
        self.assertIn("- [Rooms](https://www.bandra.example/rooms): Sea-facing rooms and suites.", content)
        self.assertNotIn("Duplicate", content)
        self.assertNotIn("Invented", content)
        self.assertNotIn("## Empty", content)
        self.assertTrue(res.json()["check_passed"])

    def test_the_brands_own_pages_lead_the_prompt_and_the_check(self):
        with (
            mock.patch(f"{SVC}.brand_facts", return_value="Old note: a design agency."),
            mock.patch(f"{SVC}.display_name", return_value="Bandra House"),
            mock.patch(f"{SVC}.brand_card", return_value="card"),
            mock.patch(f"{SVC}._page_text", return_value="Boutique hotel with sea-facing rooms."),
            mock.patch(f"{SVC}.ask_structured", return_value=PLAN) as ask,
            mock.patch(f"{SVC}.fact_check_text", return_value=SafetyVerdict(True, ())) as check,
        ):
            self.client.post(self.endpoint, {"email": OWNER}, format="json")
        prompt = ask.call_args.args[0]
        self.assertLess(prompt.index("Boutique hotel"), prompt.index("Old note"))
        self.assertIn("this is the truth", prompt)
        self.assertTrue(check.call_args.args[2].startswith("THE BRAND'S OWN LIVE PAGES"))

    def test_reports_the_fact_check(self):
        res, _ = self.draft(verdict=SafetyVerdict(False, ("Says 5 stars; not in the facts.",)))
        self.assertFalse(res.json()["check_passed"])
        self.assertEqual(res.json()["check_issues"], ["Says 5 stars; not in the facts."])

    def test_strangers_are_refused_without_spending_a_call(self):
        res, ask = self.draft(email=STRANGER)
        self.assertEqual(res.status_code, 404)
        ask.assert_not_called()

    def test_explains_when_there_are_no_pages(self):
        PageScore.objects.all().delete()
        res, _ = self.draft()
        self.assertEqual(res.status_code, 400)
        self.assertIn("Run an analysis first", res.json()["detail"])
