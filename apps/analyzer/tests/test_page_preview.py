"""Page Enhancer preview: script-free page copies, brand-only access, and the page list
fallback that reads the live sitemap when there is no sitemap audit.

Run: python manage.py test apps.analyzer.tests.test_page_preview --settings=config.settings.test
"""

from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, PageScore
from apps.analyzer.services import content_optimisation, page_preview
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"

PAGE = """<html><head><title>Shop</title>
<meta http-equiv="refresh" content="0;url=https://evil.example/">
<link rel="stylesheet" href="/styles.css"><link rel="modulepreload" href="/app.js">
<script>alert('x')</script></head>
<body onload="steal()"><h1 class="hero">Invest in everything</h1>
<a href="javascript:alert(1)">Bad link</a>
<img data-src="/real.jpg" src="data:image/gif;base64,R0lGOD">
<iframe src="https://ads.example/"></iframe>
<noscript><p>Shown without scripts</p></noscript></body></html>"""


class CleanHtmlTests(SimpleTestCase):
    def setUp(self):
        self.html = page_preview.clean_html(PAGE, "https://shop.example/products/a")

    def test_removes_every_way_to_run_code(self):
        for unwanted in (
            "<script",
            "alert('x')",
            "onload",
            "javascript:",
            "<iframe",
            "http-equiv",
            "modulepreload",
        ):
            self.assertNotIn(unwanted, self.html)

    def test_keeps_markup_styles_and_resolves_relative_links(self):
        self.assertIn("Invest in everything", self.html)
        self.assertIn('href="/styles.css"', self.html)
        self.assertIn('<base href="https://shop.example/products/a"', self.html)
        self.assertIn("Shown without scripts", self.html)

    def test_lazy_images_get_their_real_source(self):
        self.assertIn('src="/real.jpg"', self.html)

    def test_same_site_ignores_www_and_refuses_other_hosts(self):
        self.assertTrue(page_preview.same_site("https://shop.example/", "https://www.shop.example/a"))
        self.assertFalse(page_preview.same_site("https://shop.example/", "https://evil.example/"))
        self.assertFalse(page_preview.same_site("https://shop.example/", "file:///etc/passwd"))


class PreviewEndpointTests(TestCase):
    def setUp(self):
        cache.clear()
        self.org = Organization.objects.create(name="Shop", url="https://shop.example/", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            organization=self.org, url="https://shop.example/", email=OWNER, status="complete"
        )
        self.client = APIClient()
        self.endpoint = f"/api/analyzer/runs/s/{self.run.slug}/content/sections/preview/"

    @override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
    def test_owner_gets_cleaned_page_and_it_is_cached(self):
        cache.clear()
        with mock.patch.object(page_preview, "fetch_html", return_value=PAGE) as fetch:
            first = self.client.get(self.endpoint, {"email": OWNER, "url": "https://shop.example/a"})
            again = self.client.get(self.endpoint, {"email": OWNER, "url": "https://shop.example/a"})
        self.assertEqual(first.status_code, 200)
        self.assertNotIn("<script", first.json()["html"])
        self.assertEqual(again.json()["html"], first.json()["html"])
        fetch.assert_called_once()

    def test_stranger_gets_404_and_nothing_is_fetched(self):
        with mock.patch.object(page_preview, "fetch_html") as fetch:
            res = self.client.get(self.endpoint, {"email": STRANGER, "url": "https://shop.example/a"})
        self.assertEqual(res.status_code, 404)
        fetch.assert_not_called()

    def test_other_sites_are_refused(self):
        with mock.patch.object(page_preview, "fetch_html") as fetch:
            res = self.client.get(self.endpoint, {"email": OWNER, "url": "http://169.254.169.254/"})
        self.assertEqual(res.status_code, 400)
        fetch.assert_not_called()

    def test_unreachable_page_is_a_clear_error(self):
        with mock.patch.object(
            page_preview, "fetch_html", side_effect=page_preview.PreviewError("Couldn't reach the page.")
        ):
            res = self.client.get(self.endpoint, {"email": OWNER, "url": "https://shop.example/a"})
        # Not a 5xx: Cloudflare swaps those for its own page and the browser loses the reason.
        self.assertEqual(res.status_code, 422)
        self.assertEqual(res.json()["detail"], "Couldn't reach the page.")


class BlockedSiteTests(SimpleTestCase):
    def _answer(self, status):
        resp = mock.Mock(status_code=status, ok=status < 400, headers={"Content-Type": "text/html"})
        session = mock.Mock()
        session.get.return_value = resp
        return mock.patch.object(page_preview, "guarded_session", return_value=session)

    def test_bot_protection_refusals_say_the_site_blocks_us(self):
        for status in (401, 403, 429):
            with self._answer(status), self.assertRaises(page_preview.PreviewError) as caught:
                page_preview.fetch_html("https://www.fiverr.example/about")
            self.assertEqual(str(caught.exception), page_preview.BLOCKED_MESSAGE)

    def test_other_errors_keep_their_status(self):
        with self._answer(404), self.assertRaises(page_preview.PreviewError) as caught:
            page_preview.fetch_html("https://shop.example/gone")
        self.assertEqual(str(caught.exception), "The page answered 404.")


class DiscoveredPagesTests(TestCase):
    def setUp(self):
        cache.clear()
        self.org = Organization.objects.create(name="Shop", url="https://shop.example/", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            organization=self.org,
            url="https://shop.example/",
            email=OWNER,
            status="complete",
            brand_name="Shop",
        )

    def test_lists_homepage_scored_pages_and_sitemap_without_duplicates_or_other_sites(self):
        PageScore.objects.create(analysis_run=self.run, url="https://shop.example/collections/all")
        sitemap = {
            "urls": [
                "https://www.shop.example/collections/all/",
                "https://shop.example/about",
                "https://cdn.other.example/x",
            ]
        }
        with mock.patch.object(page_preview, "discover_sitemap", return_value=sitemap):
            pages = content_optimisation.list_pages_for_run(self.run)
        self.assertEqual([p["path"] for p in pages], ["/", "/collections/all", "/about"])
        self.assertEqual(pages[0]["title"], "Shop")

    def test_falls_back_to_homepage_when_nothing_is_found(self):
        with mock.patch.object(page_preview, "discover_sitemap", return_value={"urls": []}):
            pages = content_optimisation.list_pages_for_run(self.run)
        self.assertEqual([p["url"] for p in pages], ["https://shop.example/"])


class PreviousScanTests(TestCase):
    """A rescan keeps the scan it replaces, one level deep, so the two can be compared."""

    def setUp(self):
        from apps.analyzer.services import page_section_audit

        self.svc = page_section_audit
        self.org = Organization.objects.create(name="Shop", url="https://shop.example/", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            organization=self.org, url="https://shop.example/", email=OWNER, status="complete"
        )

    def result(self, score):
        return {
            "url": "https://shop.example/",
            "score": score,
            "sections": [{"index": 0}],
            "scanned_at": f"t{score}",
        }

    def test_first_scan_has_no_previous(self):
        self.svc.save_audit(self.run, "https://shop.example/", self.result(10))
        saved = self.svc.saved_audit(self.run, "https://shop.example/")
        self.assertNotIn("previous", saved)
        self.assertEqual(saved["scanned_at"], "t10")

    def test_rescan_keeps_only_the_scan_before_it(self):
        for score in (10, 20, 30):
            self.svc.save_audit(self.run, "https://shop.example/", self.result(score))
        saved = self.svc.saved_audit(self.run, "https://shop.example/")
        self.assertEqual(saved["score"], 30)
        self.assertEqual(saved["previous"]["score"], 20)
        self.assertNotIn("previous", saved["previous"])


@override_settings(SITE_AUDIT_URL="http://site-audit:8040", SITE_AUDIT_TOKEN="t")
class RenderedReadTests(SimpleTestCase):
    """With the Site Audit service set up, pages are read in its headless Chromium."""

    def _post(self, status, body):
        resp = mock.Mock(status_code=status)
        resp.json.return_value = body
        return mock.patch("apps.analyzer.site_audit.client.requests.post", return_value=resp)

    def test_preview_uses_the_rendered_page(self):
        with (
            self._post(200, {"html": "<html><body>Rendered</body></html>"}) as post,
            mock.patch.object(page_preview, "fetch_html") as fetch,
        ):
            self.assertIn("Rendered", page_preview.read_page("https://acme.example/"))
        self.assertTrue(post.call_args.args[0].endswith("/api/render"))
        fetch.assert_not_called()

    def test_bot_protection_asks_the_owner_to_allow_us(self):
        with self._post(403, {"error": "blocked"}):
            with self.assertRaises(page_preview.PreviewError) as err:
                page_preview.read_page("https://acme.example/")
        self.assertIn("SignalorBot", str(err.exception))

    def test_a_failed_render_says_why(self):
        with self._post(502, {"error": "The page rendered empty."}):
            with self.assertRaises(page_preview.PreviewError) as err:
                page_preview.read_page("https://acme.example/")
        self.assertEqual(str(err.exception), "The page rendered empty.")
