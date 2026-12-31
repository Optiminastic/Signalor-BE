"""Backlinks explorer pages and the comparison overview.

DataForSEO is never called: the client functions are patched. What matters:

1. **Filters are whitelisted.** Only known keys reach DataForSEO, with checked values;
   a bad value is a 400 and costs nothing.
2. **Only the brand and its tracked competitors can be explored or compared.**
3. **Each distinct query is cached for a month**, so paging back or reopening is free.
4. **A verified stranger gets 404.**
"""

from unittest.mock import patch

from django.test import TestCase

from apps.analyzer.models import (
    AnalysisRun,
    BacklinkProduct,
    BacklinkProfileCache,
    BacklinkProvider,
    Competitor,
)
from apps.analyzer.services import backlink_explorer as bx
from apps.integrations.services.dataforseo import DataForSEOError
from apps.organizations.models import Organization

DFS = "apps.integrations.services.dataforseo"
LINK = {
    "url_from": "https://blog.example/post",
    "domain_from": "blog.example",
    "page_from_title": " A post ",
    "url_to": "https://acme.com/",
    "anchor": "acme",
    "item_type": "anchor",
    "dofollow": True,
    "attributes": None,
    "domain_from_rank": 55,
    "page_from_rank": 30,
    "first_seen": "2026-10-05 10:00:00 +00:00",
    "is_new": True,
}


class _Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", owner_email="o@acme.com")
        self.run = AnalysisRun.objects.create(
            url="https://www.acme.com/", organization=self.org, brand_name="Acme"
        )
        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://rival.io/")

    def _get(self, path, **params):
        return self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/backlinks/{path}", params)


class QueryTests(TestCase):
    def test_backlink_filters_become_dataforseo_filters(self):
        q = bx.parse_query(
            "backlinks",
            {
                "anchor": "acme",
                "from": "https://www.Blog.example/x",
                "follow": "nofollow",
                "status": "lost",
                "per_domain": "1",
            },
        )
        task = bx.dataforseo_task(q)
        self.assertEqual(task["mode"], "one_per_domain")
        self.assertEqual(task["backlinks_status_type"], "lost")
        self.assertEqual(
            task["filters"],
            [
                ["anchor", "=", "acme"],
                "and",
                ["domain_from", "=", "blog.example"],
                "and",
                ["dofollow", "=", False],
            ],
        )

    def test_unknown_keys_are_dropped_and_bad_values_rejected(self):
        q = bx.parse_query("anchors", {"q": "x", "follow": "follow", "evil": "1"})
        self.assertEqual(q.filters, {"q": "x"})
        for section, params in [
            ("backlinks", {"follow": "maybe"}),
            ("domains", {"band": "1-2"}),
            ("anchors", {"sort": "nope"}),
            ("nope", {}),
        ]:
            with self.assertRaises(bx.QueryError):
                bx.parse_query(section, params)

    def test_authority_band_and_paging(self):
        task = bx.dataforseo_task(bx.parse_query("domains", {"band": "41-60", "page": "3"}))
        self.assertEqual((task["offset"], task["limit"]), (50, 25))
        self.assertEqual(task["filters"], [["rank", ">=", 41], "and", ["rank", "<=", 60]])

    def test_anchor_labels(self):
        tokens = bx.brand_tokens("3D Printing Store", "the3dprintingstore.in")
        cases = {
            "high quality dofollow backlinks da 50 pa 40 premium pbn": "spam",
            "the3dprintingstore.in": "url",
            "The 3D Printing Store India": "branded",
            "visit website": "generic",
            "night lamp": "keyword",
            "": "empty",
        }
        for anchor, label in cases.items():
            self.assertEqual(bx.anchor_label(anchor, tokens), label, anchor)


class ExploreViewTests(_Base):
    @patch(f"{DFS}.fetch_backlink_rows", return_value=([LINK], 1))
    def test_returns_shaped_rows_and_caches_each_query(self, fetch):
        for _ in range(2):
            r = self._get("explore/backlinks/", anchor="acme")
            self.assertEqual(r.status_code, 200)
        self.assertEqual(fetch.call_count, 1)
        row = r.json()["rows"][0]
        self.assertEqual((row["title"], row["kind"], row["is_new"]), ("A post", "text", True))
        self.assertEqual(r.json()["filters"], {"anchor": "acme"})
        self._get("explore/backlinks/", anchor="other")
        self.assertEqual(fetch.call_count, 2)

    @patch(f"{DFS}.fetch_backlink_rows")
    def test_untracked_domain_and_bad_filter_never_reach_dataforseo(self, fetch):
        self.assertEqual(self._get("explore/backlinks/", domain="random.com").status_code, 404)
        self.assertEqual(self._get("explore/domains/", band="5-6").status_code, 400)
        self.assertEqual(self._get("explore/secrets/").status_code, 400)
        fetch.assert_not_called()

    @patch(f"{DFS}.fetch_backlink_rows", return_value=([], 0))
    def test_verified_stranger_gets_404(self, fetch):
        from core.auth.jwt import VerifiedUser

        with patch(
            "rest_framework.request.Request.user",
            new_callable=lambda: property(lambda _s: VerifiedUser(email="x@other.com")),
        ):
            self.assertEqual(self._get("explore/anchors/").status_code, 404)
            self.assertEqual(self._get("compare/").status_code, 404)
        fetch.assert_not_called()


class CompareTests(_Base):
    @patch(
        f"{DFS}.fetch_domain_intersection",
        return_value=[{"domain_intersection": {"1": {"domain": "dir.example", "rank": 40, "backlinks": 3}}}],
    )
    @patch(f"{DFS}.fetch_referring_domain_count", return_value=2)
    @patch(f"{DFS}.fetch_backlink_history", return_value=[])
    @patch(f"{DFS}.fetch_backlink_summary", return_value={"referring_domains": 20, "backlinks": 50})
    def test_compare_rows_bands_and_gap_with_offer(self, *_mocks):
        provider = BacklinkProvider.objects.create(slug="v", display_name="V")
        BacklinkProduct.objects.create(
            provider=provider, sku="d", domain="dir.example", retail_price_cents=10000, currency="INR"
        )
        body = self._get("compare/").json()
        self.assertEqual([r["domain"] for r in body["rows"]], ["acme.com", "rival.io"])
        self.assertEqual(
            body["rows"][0]["bands"], {"81-100": 2, "61-80": 2, "41-60": 2, "21-40": 2, "0-20": 12}
        )
        gap = body["gap"][0]
        self.assertEqual((gap["domain"], gap["backlinks"]), ("dir.example", [3]))
        self.assertFalse(gap["offer"]["ai_cited"])


class ComparePartialTests(_Base):
    """A refused extra (bands, link gap, one competitor) must not hide the whole Overview."""

    @patch(f"{DFS}.fetch_domain_intersection", side_effect=DataForSEOError("40501 invalid field"))
    @patch(f"{DFS}.fetch_referring_domain_count", side_effect=DataForSEOError("40501 invalid field"))
    @patch(f"{DFS}.fetch_backlink_history", return_value=[])
    @patch(f"{DFS}.fetch_backlink_summary", return_value={"referring_domains": 20, "backlinks": 50})
    def test_failed_bands_and_gap_leave_the_rest(self, *_mocks):
        response = self._get("compare/")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual([r["domain"] for r in body["rows"]], ["acme.com", "rival.io"])
        self.assertIsNone(body["rows"][0]["bands"])
        self.assertEqual(body["gap"], [])
        self.assertTrue(body["gap_unavailable"])

    @patch(f"{DFS}.fetch_domain_intersection", return_value=[])
    @patch(f"{DFS}.fetch_referring_domain_count", return_value=1)
    @patch(f"{DFS}.fetch_backlink_history", return_value=[])
    @patch(f"{DFS}.fetch_backlink_summary")
    def test_a_failing_competitor_is_skipped_but_the_brand_is_not(self, summary, *_mocks):
        def by_domain(domain, *a, **k):
            if domain == "rival.io":
                raise DataForSEOError("40400 not found")
            return {"referring_domains": 5, "backlinks": 9}

        summary.side_effect = by_domain
        body = self._get("compare/").json()
        self.assertEqual([r["domain"] for r in body["rows"]], ["acme.com"])
        self.assertEqual(body["unavailable"], ["rival.io"])

        summary.side_effect = DataForSEOError("40200 payment required")
        BacklinkProfileCache.objects.all().delete()
        self.assertEqual(self._get("compare/").status_code, 502)


class DemoModeTests(_Base):
    """The local demo data obeys the same filters, and is off unless DEBUG is on."""

    def test_demo_needs_debug(self):
        from apps.integrations.services import dataforseo

        with self.settings(DATAFORSEO_DEMO=True, DEBUG=False):
            self.assertFalse(dataforseo._demo())
        with self.settings(DATAFORSEO_DEMO=True, DEBUG=True):
            self.assertTrue(dataforseo._demo())

    def test_demo_filters_link_anchors_to_backlinks(self):
        with self.settings(DATAFORSEO_DEMO=True, DEBUG=True):
            anchors = self._get("explore/anchors/").json()["rows"]
            top = next(a for a in anchors if a["anchor"])
            links = self._get("explore/backlinks/", anchor=top["anchor"]).json()
            self.assertEqual(links["total"], top["backlinks"])
            self.assertTrue(all(r["anchor"] == top["anchor"] for r in links["rows"]))


class CompareDomainTests(_Base):
    """Brands can add their own domains to compare; strangers and bad input cannot."""

    def _as(self, email):
        from core.auth.jwt import VerifiedUser

        return patch(
            "rest_framework.request.Request.user",
            new_callable=lambda: property(lambda _s: VerifiedUser(email=email)),
        )

    def _post(self, domain):
        return self.client.post(
            f"/api/analyzer/runs/s/{self.run.slug}/backlinks/compare/domains/",
            {"domain": domain},
            content_type="application/json",
        )

    def test_owner_adds_a_domain_and_can_then_explore_it(self):
        with self._as("o@acme.com"):
            r = self._post("https://www.Other-Shop.com/about")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["domain"], "other-shop.com")
        added = [d for d in r.json()["domains"] if d["source"] == "added"]
        self.assertEqual([d["domain"] for d in added], ["other-shop.com"])
        with patch(f"{DFS}.fetch_backlink_rows", return_value=([], 0)):
            self.assertEqual(self._get("explore/anchors/", domain="other-shop.com").status_code, 200)

    def test_bad_duplicate_and_over_the_cap_are_refused(self):
        from apps.analyzer.services.backlink_profile import MAX_ADDED_DOMAINS

        with self._as("o@acme.com"):
            for bad in ("not a domain", "localhost", "rival.io", "acme.com"):
                self.assertEqual(self._post(bad).status_code, 400, bad)
            for i in range(MAX_ADDED_DOMAINS):
                self.assertEqual(self._post(f"site{i}.com").status_code, 201)
            self.assertEqual(self._post("one-more.com").status_code, 400)

    def test_unverified_and_stranger_cannot_add_or_remove(self):
        self.assertEqual(self._post("other.com").status_code, 401)
        with self._as("x@other.com"):
            self.assertEqual(self._post("other.com").status_code, 404)

    def test_remove_only_touches_added_domains(self):
        url = f"/api/analyzer/runs/s/{self.run.slug}/backlinks/compare/domains/"
        with self._as("o@acme.com"):
            self._post("other.com")
            self.assertEqual(self.client.delete(f"{url}?domain=rival.io").status_code, 404)
            r = self.client.delete(f"{url}?domain=other.com")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("other.com", [d["domain"] for d in r.json()["domains"]])
