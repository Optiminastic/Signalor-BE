"""The Fix tab's list and Excel file: proof for everyone, the steps with a plan."""

from io import BytesIO
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.accounts import result_preview
from apps.accounts.models import Subscription
from apps.analyzer.models import AnalysisRun, Recommendation, UserAction
from apps.analyzer.services import fix_offer, fix_sheet
from apps.analyzer.services.citation_gaps import CitationGap
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

OWNER = "owner@brand.in"
ENFORCED = {"SUBSCRIPTION_REQUIRED": "true"}
GAPS = "apps.analyzer.services.cited_sites.collect_gaps"


def gap(domain, *, competitor=False):
    return mock.Mock(
        spec=CitationGap, domain=domain, prompts_won=2, engines=["claude"], is_competitor=competitor
    )


class FixReportCase(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://brand.in", email=OWNER, brand_name="Brand", organization=self.org, status="complete"
        )
        self.minor = self.rec("No main heading", "technical", "low", "1. Minor secret step")
        self.major = self.rec(
            "Page not found",
            "technical",
            "critical",
            "1. Redirect it\n2. Check it\n3. For your web developer: use a 301",
            pages=12,
        )
        self.text = self.rec("Answer the question", "content", "medium", "Write the page")
        gaps = mock.patch(GAPS, return_value=[gap("news.com"), gap("rival.com", competitor=True)])
        gaps.start()
        self.addCleanup(gaps.stop)

    def rec(self, title, pillar, priority, action, pages=1):
        urls = [f"https://brand.in/p{n}" for n in range(min(pages, 11))]
        return Recommendation.objects.create(
            analysis_run=self.run, title=title, pillar=pillar, category=pillar, priority=priority,
            description="d", action=action, affected_pages=urls, evidence={"pages": pages},
        )  # fmt: skip

    def get(self, route="fix-list", email=OWNER):
        with mock.patch.dict("os.environ", ENFORCED), signed_in(email):
            return self.client.get(reverse(f"analyzer:{route}", kwargs={"slug": self.run.slug}))

    def group(self, key):
        return next(g for g in self.get().json()["groups"] if g["key"] == key)


class FixListTests(FixReportCase):
    def test_without_a_plan_every_problem_has_proof_but_only_the_first_has_steps(self):
        response = self.get()
        first, second = response.json()["groups"][0]["items"]
        self.assertEqual((first["title"], first["steps"]), ("Page not found", ["Redirect it", "Check it"]))
        self.assertEqual((first["severity"], second["severity"]), ("critical", "notice"))
        self.assertEqual((first["pages_total"], len(first["pages"])), (12, 11))
        self.assertNotIn("developer", response.content.decode())
        self.assertEqual((second["locked"], second["steps"]), (True, []))
        self.assertEqual(second["pages"], ["https://brand.in/p0"])
        self.assertNotIn("secret", response.content.decode())

    def test_with_a_plan_every_fix_has_its_steps(self):
        Subscription.objects.create(email=OWNER, plan="starter", status="active")
        items = self.group("on_page")["items"]
        self.assertEqual([i["locked"] for i in items], [False, False])
        self.assertEqual(items[1]["steps"], ["Minor secret step"])

    def test_every_fix_has_its_steps_during_the_open_days(self):
        result_preview.start(OWNER, self.run.url)
        items = self.group("on_page")["items"]
        self.assertEqual([i["locked"] for i in items], [False, False])
        self.assertEqual(items[1]["steps"], ["Minor secret step"])

    def test_finished_fixes_are_left_out(self):
        UserAction.objects.create(
            user_email=OWNER, analysis_run=self.run, recommendation=self.major, title="x", status="verified"
        )
        self.assertEqual([i["title"] for i in self.group("on_page")["items"]], ["No main heading"])

    def test_a_site_is_counted_once_and_rivals_never(self):
        self.rec("Get mentioned on news.com", "ai_visibility", "high", "Ask them")
        off_page = self.group("off_page")
        self.assertEqual((off_page["count"], off_page["items"]), (1, []))

    def test_no_task_asks_for_a_site_nobody_can_get_on(self):
        self.rec("Get mentioned on g2.com", "ai_visibility", "high", "Ask them")
        with mock.patch(GAPS, return_value=[gap("news.com"), gap("g2.com")]):
            off_page = self.group("off_page")
        self.assertEqual((off_page["count"], off_page["items"]), (1, []))

    def test_someone_else_cannot_read_them(self):
        self.assertEqual(self.get(email="other@x.com").status_code, 404)
        self.assertEqual(self.get("fix-report", email="other@x.com").status_code, 404)


class FixOfferTests(SimpleTestCase):
    def offer(self, code, **group):
        return fix_offer.for_fix(code, **{"off_page": False, "content": False, **group})

    def test_says_only_what_the_app_does(self):
        self.assertEqual(self.offer("sa:title_missing"), fix_offer.AGENT)
        self.assertEqual(self.offer("sa:http5xx"), fix_offer.RECHECK)
        self.assertEqual(self.offer("sa:thin_content", content=True), fix_offer.PAGE_TEXT)
        self.assertEqual(self.offer("geo_prompt_lost", content=True), fix_offer.ARTICLE)
        self.assertEqual(self.offer("geo_citation_gap", off_page=True), fix_offer.PITCH)


class FixSheetTests(FixReportCase):
    def book(self):
        response = self.get("fix-report")
        self.assertEqual(response.status_code, 200)
        return load_workbook(BytesIO(response.content))

    def words(self, book):
        return " ".join(str(c.value) for sheet in book for row in sheet.iter_rows() for c in row if c.value)

    def row_of(self, sheet, text, column=2):
        return next(r for r in range(1, sheet.max_row + 1) if sheet.cell(r, column).value == text)

    def test_one_sheet_with_a_table_per_group(self):
        book = self.book()
        self.assertEqual(book.sheetnames, ["Fixes"])
        rows = [self.row_of(book.active, t, 1) for t in ("On-page (2)", "Off-page (1)", "Content (1)")]
        self.assertEqual(rows, sorted(rows))
        self.row_of(book.active, "news.com")

    def test_starts_with_a_summary(self):
        sheet = self.book().active
        row = self.row_of(sheet, "On-page")
        self.assertEqual([sheet.cell(row, c).value for c in (1, 3, 4)], [2, "Page not found", 1])
        self.assertEqual(sheet.cell(row + 1, 3).value, "news.com")
        self.assertEqual([sheet.cell(row + 3, c).value for c in (1, 2, 4)], [4, "Total", 1])
        self.assertLess(row, self.row_of(sheet, "On-page (2)", 1))

    def test_one_row_per_page_with_its_link(self):
        sheet = self.book().active
        row = self.row_of(sheet, "Page not found")
        self.assertEqual(sheet.cell(row, 3).hyperlink.target, "https://brand.in/p0")
        self.assertEqual(sheet.cell(row, 7).value, "1. Redirect it\n2. Check it")
        self.assertEqual(sheet.cell(row, 6).value, fix_offer.RECHECK)
        self.assertEqual(sheet.cell(row + 10, 1).value, "Critical")
        self.assertEqual(sheet.cell(row + 11, 3).value, "and 1 more")

    def test_the_steps_follow_the_plan(self):
        free = self.words(self.book())
        self.assertNotIn("secret", free)
        self.assertIn(fix_sheet.LOCKED_TEXT, free)
        Subscription.objects.create(email=OWNER, plan="starter", status="active")
        paid = self.words(self.book())
        self.assertIn("Minor secret step", paid)
        self.assertNotIn(fix_sheet.LOCKED_TEXT, paid)

    def test_text_from_a_site_never_becomes_a_formula(self):
        self.rec('=HYPERLINK("http://bad.com")', "content", "high", "x")
        sheet = self.book().active
        cell = sheet.cell(self.row_of(sheet, '=HYPERLINK("http://bad.com")'), 2)
        self.assertEqual((cell.data_type, cell.value), ("s", '=HYPERLINK("http://bad.com")'))
