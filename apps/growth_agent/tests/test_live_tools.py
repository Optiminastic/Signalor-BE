"""Reading a live page, live traffic and search figures, and a live Google position."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils import timezone

from apps.integrations.models import Integration
from apps.integrations.services import live_reports

from ..models_apps import AppWrite
from ..services.agent import page_tools, policy, report_tools
from ..services.agent.results import Failure
from ..services.connectors import writes
from .test_chat import ChatTestCase

P = Integration.Provider
PAGE = b"""<html><head><title>Acme</title><meta name="description" content="We make things">
<link rel="canonical" href="https://acme.test/"><script type="application/ld+json">
{"@graph": [{"@type": "Organization"}, {"@type": ["FAQPage"]}]}</script></head>
<body><h1>One</h1><h3>Three</h3><h2>Two</h2><a href="/a">a</a><a href="https://other.test">b</a>
<img src="x"><img src="y" alt="y"><script>hidden()</script></body></html>"""


class DescribeTests(SimpleTestCase):
    def test_a_page_is_read_in_order(self):
        page = page_tools.describe("https://www.acme.test/", PAGE)
        self.assertEqual([h["level"] for h in page["headings"]], ["H1", "H3", "H2"])
        self.assertEqual((page["title"], page["meta_description"]), ("Acme", "We make things"))
        self.assertEqual(page["structured_data"], ["FAQPage", "Organization"])
        self.assertEqual(page["links"], {"internal": 1, "external": 1})
        self.assertEqual(page["images"], {"total": 2, "without_alt": 1})
        self.assertNotIn("hidden", page["text"])
        self.assertIn("JavaScript", page["note"])


class ReadPageTests(ChatTestCase):
    def test_only_the_brands_and_competitors_sites_can_be_read(self):
        with patch.object(page_tools, "_fetch") as fetch:
            result = page_tools.read_page(self.program, {"url": "https://attacker.test/?q=secret"})
        self.assertEqual(result.failure, Failure.NOT_ALLOWED)
        fetch.assert_not_called()

    def test_no_url_means_the_homepage_and_a_path_stays_on_the_site(self):
        home = self.program.organization.url
        with patch.object(page_tools, "_fetch", side_effect=lambda url: (url, 200, PAGE)):
            self.assertEqual(page_tools.read_page(self.program, {}).data["url"], home)
            path = page_tools.read_page(self.program, {"url": "/pricing"}).data["url"]
        self.assertTrue(path.endswith("/pricing"))

    def test_an_error_page_is_reported_not_described(self):
        with patch.object(page_tools, "_fetch", return_value=("https://x.test", 404, b"")):
            result = page_tools.read_page(self.program, {})
        self.assertIn("404", result.message)


class ReportTests(ChatTestCase):
    def connect(self, provider, metadata, org=None):
        Integration.objects.create(
            organization=org or self.program.organization,
            provider=provider,
            is_active=True,
            metadata=metadata,
        )

    def today(self, **extra):
        day = timezone.localdate().isoformat()
        return {"from": day, "to": day, "by": "total", **extra}

    def test_today_is_read_live(self):
        self.connect(P.GOOGLE_ANALYTICS, {"property_id": "1"})
        with patch.object(live_reports, "ga4_report", return_value=[{"sessions": 7}]) as report:
            result = report_tools.get_traffic(self.program, self.today())
        self.assertEqual(result.data["rows"], [{"sessions": 7}])
        self.assertIn("still being collected", result.data["note"])
        self.assertEqual(report.call_args.args[1].start, timezone.localdate())

    def test_not_connected_offers_the_way_to_connect(self):
        self.connect(P.GOOGLE_ANALYTICS, {"property_id": "1"}, org=self.other_org)
        result = report_tools.get_traffic(self.program, self.today())
        self.assertIn("not connected", result.message)
        self.assertIsNotNone(result.prompt)

    def test_bad_input_is_refused_with_a_hint(self):
        self.connect(P.GOOGLE_ANALYTICS, {"property_id": "1"})
        future = (timezone.localdate() + timedelta(days=30)).isoformat()
        for args in ({"from": "yesterday"}, {"to": future}, self.today(by="astrology")):
            result = report_tools.get_traffic(self.program, args)
            self.assertEqual(result.failure, Failure.INVALID)
            self.assertTrue(result.hint)

    def test_google_failing_is_a_plain_answer(self):
        self.connect(P.GOOGLE_SEARCH_CONSOLE, {"site_url": "sc-domain:x.test"})
        with patch.object(live_reports, "gsc_report", side_effect=ValueError("token=abc")):
            result = report_tools.get_search_performance(self.program, self.today())
        self.assertEqual(result.failure, Failure.UNAVAILABLE)
        self.assertNotIn("abc", result.message)

    def test_a_google_position_is_found_for_any_term(self):
        domain = report_tools.check.competitors(self.program)[0].domain
        found = {
            "organic": [
                {"position": 1, "link": "https://z.test"},
                {"position": 2, "link": f"https://www.{domain}/a"},
            ]
        }
        with patch.object(report_tools.serper, "search", return_value=found):
            result = report_tools.check_google_position(self.program, {"search": "anything"})
        self.assertEqual(result.data["positions"][0]["position"], 2)

    def test_every_caller_is_limited(self):
        for caller in (policy.CHAT, policy.CHAT_WITH_SEARCH, policy.ROUTINE, policy.BRIEF):
            for name in ("read_page", "get_traffic", "get_search_performance", "check_google_position"):
                self.assertIn(name, caller.allowed_names())
                self.assertIn(name, caller.limits)


class LiveReportQueryTests(SimpleTestCase):
    period = live_reports.Period(timezone.localdate(), timezone.localdate())

    def test_analytics_rows(self):
        def cell(value):
            return SimpleNamespace(value=value)

        row = SimpleNamespace(
            dimension_values=[cell("20261228")], metric_values=[cell("5"), cell("4"), cell("9")]
        )
        client = SimpleNamespace(run_report=lambda request, timeout: SimpleNamespace(rows=[row]))
        with patch.object(live_reports, "ga4_client", return_value=(client, "properties/1")):
            rows = live_reports.ga4_report(None, self.period, "day", 5)
        self.assertEqual(rows, [{"day": "2026-12-28", "sessions": 5, "users": 4, "page_views": 9}])

    def test_search_console_filters(self):
        connection = SimpleNamespace(metadata={"site_url": "sc-domain:x.test"})
        answer = [{"keys": ["/a"], "clicks": 2, "impressions": 10, "ctr": 0.2, "position": 3.14}]
        with (
            patch.object(live_reports, "_bearer", return_value="t"),
            patch.object(live_reports, "_query", return_value=answer) as query,
        ):
            rows = live_reports.gsc_report(connection, self.period, "page", limit=5, query_contains="shoes")
        self.assertEqual(
            rows[0], {"page": "/a", "clicks": 2, "impressions": 10, "ctr_percent": 20.0, "position": 3.1}
        )
        filters = query.call_args.args[2]["dimensionFilterGroups"][0]["filters"]
        self.assertEqual(filters, [{"dimension": "query", "operator": "contains", "expression": "shoes"}])


class WrittenLinkTests(SimpleTestCase):
    def link(self, status, preview):
        return writes.written_link(AppWrite(status=status, result_preview=preview))

    def test_only_a_finished_change_has_a_link(self):
        preview = '{"id": "1", "url": "https://www.notion.so/a"}'
        self.assertEqual(self.link(AppWrite.Status.DONE, preview), "https://www.notion.so/a")
        self.assertEqual(self.link(AppWrite.Status.PENDING, preview), "")
        self.assertEqual(self.link(AppWrite.Status.DONE, '{"url": "http://plain.test"}'), "")
