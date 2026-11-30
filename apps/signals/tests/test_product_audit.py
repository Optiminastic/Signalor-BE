"""Shopping > Product pages: parse, score, discover, run (fetching mocked) and the API."""

import json
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization
from apps.signals.models import ProductAudit, ProductAuditPage
from apps.signals.products import run as run_mod
from apps.signals.products.discover import looks_like_product, product_candidates
from apps.signals.products.parse import parse_product_page
from apps.signals.products.score import is_ready, issues_for, score

LONG = (
    "Waterproof trail running shoe with a grippy lug sole, breathable mesh and a 6mm drop, built for wet UK "
    "winters and muddy fells. A rock plate protects the forefoot and a gusseted tongue keeps grit out on long runs."
)


def page(product=None, body="", extra_head="", wrap=lambda p: p):
    script = f'<script type="application/ld+json">{json.dumps(wrap(product))}</script>' if product else ""
    head = f'<title>Trail Shoe</title><meta name="description" content="x"><link rel="canonical" href="/p">{extra_head}{script}'
    return f"<html><head>{head}</head><body><h1>Trail Shoe</h1><img src=a.jpg alt=Shoe>{body}</body></html>"


FULL = {
    "@type": "Product",
    "name": "Trail Shoe",
    "description": LONG,
    "image": ["a.jpg"],
    "brand": {"@type": "Brand", "name": "Acme"},
    "sku": "TS-1",
    "aggregateRating": {"ratingValue": 4.6},
    "offers": {
        "@type": "Offer",
        "price": "89.00",
        "priceCurrency": "GBP",
        "availability": "https://schema.org/InStock",
        "shippingDetails": {},
        "hasMerchantReturnPolicy": {},
    },
}


class ParseTests(SimpleTestCase):
    def test_a_complete_product_reads_everything(self):
        f = parse_product_page(page(FULL, body="<p>Now £89.00</p>"))
        self.assertEqual(
            (f.has_schema, f.price, f.currency, f.availability, f.brand),
            (True, "89.00", "GBP", "InStock", True),
        )
        self.assertTrue(f.price_on_page and f.sku_or_gtin and f.rating and f.shipping_or_returns and f.h1)

    def test_graph_type_lists_offer_lists_and_aggregate_offers(self):
        graph = {
            "@graph": [
                {"@type": "WebSite"},
                {
                    **FULL,
                    "@type": ["Product", "Thing"],
                    "offers": [{"@type": "AggregateOffer", "lowPrice": 70, "priceCurrency": "GBP"}],
                },
            ]
        }
        f = parse_product_page(page(graph))
        self.assertEqual((f.has_schema, f.price, f.availability), (True, "70", ""))

    def test_broken_json_ld_is_ignored_and_no_product_means_no_schema(self):
        html = page(extra_head='<script type="application/ld+json">{not json</script>')
        self.assertFalse(parse_product_page(html).has_schema)

    def test_price_must_match_what_the_page_shows(self):
        self.assertFalse(parse_product_page(page(FULL, body="<p>£79.00</p>")).price_on_page)


class ScoreTests(SimpleTestCase):
    def test_a_complete_page_scores_100_and_is_ready(self):
        f = parse_product_page(page(FULL, body="<p>£89.00</p>"))
        issues = issues_for(f, ai_blocked=False, duplicate=False)
        self.assertEqual((issues, score(issues), is_ready(f, score(issues))), ([], 100, True))

    def test_no_schema_thin_and_blocked_add_up_never_below_zero(self):
        f = parse_product_page(page(None))
        issues = issues_for(f, ai_blocked=True, duplicate=True)
        self.assertIn("no_schema", issues)
        self.assertEqual(score(issues), 100 - 30 - 10 - 10 - 6)
        self.assertFalse(is_ready(f, score(issues)))


class DiscoverTests(SimpleTestCase):
    def test_product_patterns_and_non_products(self):
        self.assertTrue(looks_like_product("https://b.co/products/trail-shoe"))
        self.assertTrue(looks_like_product("https://b.co/p/123"))
        self.assertFalse(looks_like_product("https://b.co/blog/products/why"))
        self.assertFalse(looks_like_product("https://b.co/about"))

    def test_without_matches_a_sample_is_returned_to_filter_by_schema(self):
        urls, matched = product_candidates(
            ["https://b.co/", "https://b.co/trail-shoe", "https://b.co/blog/x"]
        )
        self.assertEqual((urls, matched), (["https://b.co/trail-shoe"], False))


class _Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", owner_email="o@b.co", url="https://b.co")
        self.run = AnalysisRun.objects.create(url="https://b.co", organization=self.org, email="o@b.co")

    def audit_with(self, urls, pages, allowed=None):
        audit = ProductAudit.objects.create(organization=self.org, site_url="https://b.co")
        with (
            mock.patch.object(run_mod, "discover_sitemap", return_value={"urls": urls, "error": ""}),
            mock.patch.object(run_mod, "fetch_robots", return_value={"allowed": allowed or {}}),
            mock.patch.object(run_mod, "fetch_html", side_effect=lambda u: pages.get(u)),
            mock.patch.object(run_mod.time, "sleep"),
        ):
            run_mod.run_product_audit(audit.id)
        audit.refresh_from_db()
        return audit


class RunTests(_Base):
    def test_products_are_scored_duplicates_found_and_failures_counted(self):
        thin = {**FULL, "description": "Same short-ish copy used on two products, long enough to compare."}
        pages = {
            "https://b.co/products/a": page(FULL, body="£89.00"),
            "https://b.co/products/b": page(thin, body="£89.00"),
            "https://b.co/products/c": page(thin, body="£89.00"),
        }
        audit = self.audit_with([*pages, "https://b.co/products/broken"], pages)
        self.assertEqual((audit.status, audit.product_count, audit.pages_failed), ("done", 3, 1))
        # A short copied description costs 16 points (thin + duplicate): 84, still over the ready line.
        self.assertEqual(ProductAuditPage.objects.get(url="https://b.co/products/b").score, 84)
        dupes = sum("duplicate_description" in p.issues for p in ProductAuditPage.objects.all())
        self.assertEqual(dupes, 2)

    def test_sampled_pages_count_only_with_product_schema(self):
        pages = {"https://b.co/trail-shoe": page(FULL), "https://b.co/team": page(None)}
        audit = self.audit_with(list(pages), pages)
        self.assertEqual(audit.product_count, 1)
        self.assertIn("Product schema", audit.note)

    def test_nothing_found_says_why(self):
        audit = self.audit_with([], {})
        self.assertEqual(
            (audit.status, audit.product_count, audit.note),
            ("done", 0, "No product pages found in the sitemap."),
        )

    def test_ai_crawlers_blocked_in_robots_is_flagged(self):
        pages = {"https://b.co/products/a": page(FULL, body="£89.00")}
        self.audit_with(list(pages), pages, allowed={"GPTBot": False})
        self.assertIn("ai_blocked", ProductAuditPage.objects.get().issues)


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class ApiTests(_Base):
    def call(self, method, path, email="o@b.co"):
        with mock.patch("core.auth.identity.verified_email", return_value=email):
            return getattr(self.client, method)(f"/api/signals/runs/s/{self.run.slug}/{path}")

    def test_start_runs_in_the_background_and_a_second_start_is_409(self):
        with mock.patch.object(run_mod, "run_in_background_with_status") as bg:
            self.assertEqual(self.call("post", "products/audit/").status_code, 202)
            bg.assert_called_once()
            self.assertEqual(self.call("post", "products/audit/").status_code, 409)

    def test_latest_audit_summary_and_scoping(self):
        self.assertIsNone(self.call("get", "products/").json()["audit"])
        pages = {"https://b.co/products/a": page(FULL, body="£89.00"), "https://b.co/products/b": page(None)}
        self.audit_with(list(pages), pages)
        body = self.call("get", "products/").json()["audit"]
        self.assertEqual((body["product_count"], body["ready_count"], body["missing_schema"]), (2, 1, 1))
        self.assertEqual(body["pages"][0]["issues"][0]["code"], "no_schema")  # worst first
        self.assertEqual(body["top_issues"][0]["count"], 1)
        self.assertEqual(self.call("get", "products/", email="x@evil.com").status_code, 404)


class PoliteFetchTests(SimpleTestCase):
    """Stores behind Cloudflare answer bursts with 429; the audit waits and retries once."""

    def resp(self, status, retry_after=None):
        headers = {"content-type": "text/html; charset=utf-8"}
        if retry_after is not None:
            headers["retry-after"] = retry_after
        return mock.Mock(status_code=status, headers=headers, text="<html></html>")

    def test_a_429_is_retried_once_after_the_retry_after_wait(self):
        with (
            mock.patch.object(run_mod, "_http_get", side_effect=[self.resp(429, "3"), self.resp(200)]) as get,
            mock.patch.object(run_mod.time, "sleep") as sleep,
        ):
            self.assertEqual(run_mod.fetch_html("https://b.co/products/a"), "<html></html>")
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once_with(3)

    def test_a_long_retry_after_is_capped_and_a_second_429_raises(self):
        with (
            mock.patch.object(run_mod, "_http_get", side_effect=[self.resp(429, "600"), self.resp(429)]),
            mock.patch.object(run_mod.time, "sleep") as sleep,
        ):
            with self.assertRaises(run_mod.RateLimited):
                run_mod.fetch_html("https://b.co/products/a")
        sleep.assert_called_once_with(run_mod.MAX_RETRY_WAIT)

    def test_pages_are_fetched_with_a_pause_between_them(self):
        pages = {u: page(FULL) for u in ("https://b.co/products/a", "https://b.co/products/b")}
        with (
            mock.patch.object(run_mod, "fetch_html", side_effect=lambda u: pages[u]),
            mock.patch.object(run_mod.time, "sleep") as sleep,
        ):
            run_mod._check(list(pages), True)
        sleep.assert_called_once_with(run_mod.FETCH_PAUSE)  # between pages, not before the first


class RateLimitedAuditTests(_Base):
    """Real case (the3dprintingstore.in, 2026-11-30): Shopify answered every page 429."""

    def run_with(self, urls, fetch):
        audit = ProductAudit.objects.create(organization=self.org, site_url="https://b.co")
        with (
            mock.patch.object(run_mod, "discover_sitemap", return_value={"urls": urls, "error": ""}),
            mock.patch.object(run_mod, "fetch_robots", return_value={"allowed": {}}),
            mock.patch.object(run_mod, "fetch_html", side_effect=fetch) as fetched,
            mock.patch.object(run_mod.time, "sleep"),
        ):
            run_mod.run_product_audit(audit.id)
        audit.refresh_from_db()
        return audit, fetched.call_count

    def test_three_rate_limited_pages_in_a_row_stop_the_crawl_and_say_why(self):
        urls = [f"https://b.co/products/p{i}" for i in range(22)]
        audit, calls = self.run_with(urls, mock.Mock(side_effect=run_mod.RateLimited("x")))
        self.assertEqual(calls, 3)  # stopped, not 22 retries
        self.assertEqual(audit.product_count, 0)
        self.assertIn("Found 22 product pages, but the site rate-limited our crawler", audit.note)
        self.assertNotIn("No product pages found", audit.note)

    def test_partial_crawl_reports_how_far_it_got(self):
        urls = [f"https://b.co/products/p{i}" for i in range(5)]
        replies = [
            page(FULL, body="£89.00"),
            run_mod.RateLimited("x"),
            run_mod.RateLimited("x"),
            run_mod.RateLimited("x"),
        ]
        audit, _ = self.run_with(urls, mock.Mock(side_effect=replies))
        self.assertEqual(audit.product_count, 1)
        self.assertEqual(
            audit.note, "Stopped early: the site rate-limited our crawler. 1 of 5 product pages checked."
        )

    def test_pages_that_fail_for_other_reasons_are_not_called_rate_limited(self):
        audit, _ = self.run_with(["https://b.co/products/a"], lambda u: None)
        self.assertEqual(audit.note, "Found 1 product page, but none could be loaded.")
