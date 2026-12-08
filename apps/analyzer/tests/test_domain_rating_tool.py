"""Free Domain Rating tool (/api/analyzer/tools/domain-rating/).

It used to depend on Ahrefs' free endpoint (now 403 for server calls) and on an
Open PageRank key that production doesn't set. It now reads this week's
DataForSEO snapshot first and only pays for a lookup when there is none, with a
daily ceiling across all visitors.
"""

from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.analyzer.models import BacklinkSnapshot
from apps.integrations.services.dataforseo import DataForSEOError

URL = "/api/analyzer/tools/domain-rating/"
FETCH = "apps.integrations.services.dataforseo.fetch_domain_metrics"
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "dr-tool"}}
DFS = {"DATAFORSEO_LOGIN": "login", "DATAFORSEO_PASSWORD": "pw"}


@override_settings(CACHES=LOCMEM, **DFS)
class DomainRatingToolTests(TestCase):
    def setUp(self):
        cache.clear()

    def post(self, domain):
        return self.client.post(URL, {"domain": domain}, content_type="application/json")

    def test_fresh_snapshot_is_used_without_a_paid_lookup(self):
        BacklinkSnapshot.objects.create(domain="example.com", rank=543, referring_domains=1200, backlinks=9000)
        with patch(FETCH) as fetch:
            resp = self.post("https://www.example.com/pricing?x=1")
        fetch.assert_not_called()
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body["domain"], "example.com")
        self.assertEqual(body["domain_rating"], 54)
        self.assertEqual(body["referring_domains"], 1200)
        self.assertTrue(body["found"])

    def test_unknown_domain_is_looked_up_once_and_saved(self):
        with patch(FETCH, return_value={"newsite.io": {"rank": 211, "referring_domains": 40, "backlinks": 300}}) as fetch:
            first = self.post("newsite.io")
            second = self.post("newsite.io")
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(first.json()["domain_rating"], 21)
        self.assertEqual(second.json()["domain_rating"], 21)
        self.assertEqual(BacklinkSnapshot.objects.get(domain="newsite.io").rank, 211)

    def test_stale_snapshot_is_refreshed(self):
        snap = BacklinkSnapshot.objects.create(domain="old.com", rank=100)
        BacklinkSnapshot.objects.filter(pk=snap.pk).update(fetched_at=timezone.now() - timedelta(days=8))
        with patch(FETCH, return_value={"old.com": {"rank": 300, "referring_domains": 5, "backlinks": 6}}) as fetch:
            resp = self.post("old.com")
        fetch.assert_called_once()
        self.assertEqual(resp.json()["domain_rating"], 30)

    def test_domain_with_no_data_reports_not_found(self):
        with patch(FETCH, return_value={}):
            resp = self.post("brand-new-site.com")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["domain_rating"], 0)
        self.assertFalse(resp.json()["found"])

    def test_invalid_input_is_rejected_without_a_lookup(self):
        with patch(FETCH) as fetch:
            for bad in ["", "not a domain", "localhost", "http://", "x" * 300 + ".com"]:
                resp = self.post(bad)
                self.assertEqual(resp.status_code, 400, bad)
            self.assertEqual(self.client.post(URL, {"domain": ["a.com"]}, content_type="application/json").status_code, 400)
        fetch.assert_not_called()

    @override_settings(FREE_DOMAIN_RATING_DAILY_LOOKUPS=2)
    def test_paid_lookups_stop_at_the_daily_ceiling(self):
        metrics = lambda ds: {d: {"rank": 100, "referring_domains": 1, "backlinks": 1} for d in ds}  # noqa: E731
        with patch(FETCH, side_effect=metrics) as fetch:
            self.assertEqual(self.post("a1.com").status_code, 200)
            self.assertEqual(self.post("a2.com").status_code, 200)
            third = self.post("a3.com")
            # Already-known domains stay free after the ceiling.
            self.assertEqual(self.post("a1.com").status_code, 200)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(third.status_code, 503)
        self.assertEqual(third.json()["code"], "daily_limit")

    def test_upstream_error_is_a_clean_502(self):
        with patch(FETCH, side_effect=DataForSEOError("boom")):
            resp = self.post("fails.com")
        self.assertEqual(resp.status_code, 502)
        self.assertNotIn("boom", resp.content.decode())
        self.assertFalse(BacklinkSnapshot.objects.filter(domain="fails.com").exists())

    @override_settings(DATAFORSEO_LOGIN="", DATAFORSEO_PASSWORD="", OPENPAGERANK_API_KEY="")
    def test_without_any_provider_it_says_unavailable(self):
        resp = self.post("example.org")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["code"], "not_configured")


@override_settings(CACHES=LOCMEM, **DFS)
class DomainRatingThrottleTests(TestCase):
    def test_each_visitor_gets_a_daily_cap(self):
        from core.permissions.throttling import ExpensiveThrottle, FreeToolDailyThrottle

        BacklinkSnapshot.objects.create(domain="example.com", rank=500)
        cache.clear()
        # DRF reads rates at import time, so pin them on the classes.
        with patch.object(ExpensiveThrottle, "rate", "100/min", create=True), patch.object(
            FreeToolDailyThrottle, "rate", "3/day", create=True
        ):
            codes = [
                self.client.post(URL, {"domain": "example.com"}, content_type="application/json").status_code
                for _ in range(4)
            ]
        self.assertEqual(codes, [200, 200, 200, 429])
