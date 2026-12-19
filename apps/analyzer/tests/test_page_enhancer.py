"""Page Enhancer: page text extraction, own-site only, access, and suggestion checks.

Run: python manage.py test apps.analyzer.tests.test_page_enhancer --settings=config.settings.test
"""

from unittest import mock

from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun
from apps.analyzer.services import page_enhancer
from apps.analyzer.services.page_enhancer import Edit, EnhancePlan, parse_blocks
from apps.growth_agent.services.execution.safety import SafetyVerdict
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
SVC = "apps.analyzer.services.page_enhancer"

PAGE = """<html><head><title>Rooms &amp; Suites | Bandra House</title></head><body>
<nav><a>Home</a><p>Navigation text that should be ignored entirely</p></nav>
<main>
  <h1>Rooms</h1>
  <p>Our rooms are nice and you will like staying here a lot.</p>
  <p>Our rooms are nice and you will like staying here a lot.</p>
  <ul><li>Sea-facing balconies on every floor of the hotel</li><li>Wifi</li></ul>
  <p><script>var x = 1;</script>Book directly for the best rate at Bandra House.</p>
</main>
<footer><p>Copyright notice that is long enough to count as a block</p></footer>
</body></html>"""


class ParseBlocksTests(SimpleTestCase):
    def test_reads_the_pages_own_charset_from_bytes(self):
        html = '<html><head><meta charset="utf-8"></head><body><p>It’s a café you’ll love, near BKC.</p></body></html>'
        _, blocks = parse_blocks(html.encode("utf-8"))
        self.assertEqual(blocks[0]["text"], "It’s a café you’ll love, near BKC.")

    def test_reads_main_content_in_order_without_nav_footer_dupes_or_short_items(self):
        title, blocks = parse_blocks(PAGE)
        self.assertEqual(title, "Rooms & Suites | Bandra House")
        self.assertEqual(
            [(b["tag"], b["text"]) for b in blocks],
            [
                ("h1", "Rooms"),
                ("p", "Our rooms are nice and you will like staying here a lot."),
                ("li", "Sea-facing balconies on every floor of the hotel"),
                ("p", "Book directly for the best rate at Bandra House."),
            ],
        )
        self.assertEqual([b["index"] for b in blocks], [0, 1, 2, 3])
        self.assertNotIn("Navigation", " ".join(b["text"] for b in blocks))
        self.assertNotIn("Copyright", " ".join(b["text"] for b in blocks))


class EnhanceApiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://www.bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url="https://www.bandra.example/", email=OWNER, status="complete"
        )
        self.client = APIClient()
        self.endpoint = f"/api/analyzer/runs/s/{self.run.slug}/content/enhance/"

    def enhance(self, plan, email=OWNER, url="https://bandra.example/rooms", verdict=SafetyVerdict(True, ())):
        with (
            mock.patch(f"{SVC}._fetch_html", return_value=PAGE) as fetch,
            mock.patch(f"{SVC}.brand_facts", return_value="Bandra House has sea-facing rooms."),
            mock.patch(f"{SVC}.display_name", return_value="Bandra House"),
            mock.patch(f"{SVC}.brand_card", return_value="card"),
            mock.patch(f"{SVC}.ask_structured", return_value=plan) as ask,
            mock.patch(f"{SVC}.fact_check_text", return_value=verdict) as check,
        ):
            res = self.client.post(self.endpoint, {"email": email, "url": url}, format="json")
        return res, fetch, ask, check

    def test_owner_gets_checked_suggestions_for_their_page(self):
        plan = EnhancePlan(
            edits=[
                Edit(block=1, new_text="Bandra House rooms have sea-facing balconies.", reason="Specific."),
                Edit(block=1, new_text="Duplicate edit of the same block", reason="x"),
                Edit(block=99, new_text="Out of range", reason="x"),
                Edit(block=0, new_text="Rooms", reason="Unchanged, dropped"),
                Edit(block=2, new_text="   ", reason="Empty, dropped"),
            ]
        )
        res, _, ask, check = self.enhance(plan)
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(len(body["suggestions"]), 1)
        s = body["suggestions"][0]
        self.assertEqual(s["current"], "Our rooms are nice and you will like staying here a lot.")
        self.assertEqual(s["proposed"], "Bandra House rooms have sea-facing balconies.")
        self.assertTrue(body["check_passed"])
        prompt = ask.call_args.args[0]
        self.assertIn("[1] <p> Our rooms are nice", prompt)
        self.assertIn("Bandra House has sea-facing rooms.", prompt)
        # The fact check sees the proposed copy and the same knowledge.
        self.assertIn("sea-facing balconies", check.call_args.args[0])
        sources = check.call_args.args[2]
        self.assertIn("Bandra House has sea-facing rooms.", sources)
        self.assertIn("Our rooms are nice", sources)  # the page itself counts as a source

    def test_failed_fact_check_is_reported(self):
        plan = EnhancePlan(edits=[Edit(block=1, new_text="Five-star rooms since 1920.", reason="x")])
        res, *_ = self.enhance(plan, verdict=SafetyVerdict(False, ("Unsupported: 'since 1920'",)))
        self.assertFalse(res.json()["check_passed"])
        self.assertEqual(res.json()["check_issues"], ["Unsupported: 'since 1920'"])

    def test_another_site_is_refused_before_fetching(self):
        res, fetch, ask, _ = self.enhance(EnhancePlan(), url="https://evil.example/page")
        self.assertEqual(res.status_code, 400)
        fetch.assert_not_called()
        ask.assert_not_called()

    def test_stranger_is_refused(self):
        res, fetch, ask, _ = self.enhance(EnhancePlan(), email=STRANGER)
        self.assertEqual(res.status_code, 404)
        fetch.assert_not_called()
        ask.assert_not_called()

    def test_agent_unavailable_is_a_clear_error(self):
        res, *_ = self.enhance(None)
        self.assertEqual(res.status_code, 400)
        self.assertIn("Try again", res.json()["detail"])

    def test_url_is_required(self):
        res = self.client.post(self.endpoint, {"email": OWNER}, format="json")
        self.assertEqual(res.status_code, 400)


class FetchGuardTests(SimpleTestCase):
    def test_private_address_is_refused(self):
        with self.assertRaises(page_enhancer.PageEnhancerError):
            page_enhancer._fetch_html("http://127.0.0.1/admin")


class FirewallStatusTests(TestCase):
    def test_a_bot_firewall_406_gets_the_firewall_message(self):
        resp = mock.Mock(status_code=406, content=b"")
        session = mock.Mock(get=mock.Mock(return_value=resp))
        with (
            mock.patch(f"{SVC}.validate_public_url"),
            mock.patch(f"{SVC}.guarded_session", return_value=session),
            self.assertRaisesMessage(page_enhancer.PageEnhancerError, "firewall blocked"),
        ):
            page_enhancer._fetch_html("https://www.example.com/")
        self.assertIn("Accept", session.get.call_args.kwargs["headers"])
