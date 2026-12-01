"""Site errors without SiteOne: the report built from already-crawled pages."""

from unittest import mock

from bs4 import BeautifulSoup
from django.test import SimpleTestCase

from apps.analyzer.pipeline import site_report as sr
from apps.analyzer.pipeline.crawler import CrawlResult

GOOD_HEAD = (
    '<title>Acme</title><meta name="description" content="x"><link rel="canonical" href="/">'
    '<meta property="og:image" content="/i.png">'
)
WORDS = " ".join(["word"] * 200)


def page(
    url, status=200, head=GOOD_HEAD, body=f"<h1>Acme</h1><p>{WORDS}</p>", load=0.4, https=True, links=None
):
    html = f"<html><head>{head}</head><body>{body}</body></html>"
    soup = BeautifulSoup(html, "html.parser")
    return CrawlResult(
        url=url,
        status_code=status,
        html=html,
        soup=soup,
        text=soup.get_text(" "),
        load_time=load,
        is_https=https,
        internal_links=links or [],
    )


class BuildReportTests(SimpleTestCase):
    def report(self, home, pages=(), checks=(), robots=None):
        return sr.build_report(home, list(pages), list(checks), robots or {})

    def codes(self, report):
        return sorted(f["code"] for f in report["findings"])

    def test_a_clean_site_has_no_findings_and_the_dashboard_shape(self):
        r = self.report(page("https://acme.com/"))
        self.assertEqual(r["findings"], [])
        self.assertEqual(
            r["counts"], {"broken_links": 0, "redirects": 0, "security_findings": 0, "pages_crawled": 1}
        )
        self.assertIsNone(r["overall_score"])  # display only, never a score
        self.assertEqual(r["source"], "signalor")

    def test_page_problems_with_severities(self):
        bad = page("https://acme.com/blog", head="", body="<p>short</p><h1>a</h1><h1>b</h1>", load=2.3)
        r = self.report(page("https://acme.com/"), [bad])
        by_code = {f["code"]: f["status"] for f in r["findings"]}
        self.assertEqual(by_code["no_title"], "WARNING")
        self.assertEqual(by_code["h1_count"], "WARNING")
        self.assertEqual(by_code["slow"], "WARNING")
        self.assertEqual(by_code["thin_content"], "NOTICE")
        self.assertEqual(r["severity_counts"]["WARNING"], 4)  # title, meta description, h1, slow

    def test_noindex_on_the_home_page_is_critical(self):
        home = page("https://acme.com/", head=GOOD_HEAD + '<meta name="robots" content="noindex">')
        self.assertEqual(self.report(home)["findings"][0]["status"], "CRITICAL")

    def test_broken_redirect_and_blocked_links(self):
        checks = [
            sr.LinkCheck("https://acme.com/a", 404, False),
            sr.LinkCheck("https://acme.com/b", 301, True),
            sr.LinkCheck("https://acme.com/c", 429, False),
            sr.LinkCheck("https://acme.com/d", 0, False),
        ]
        r = self.report(page("https://acme.com/"), checks=checks)
        self.assertEqual(r["counts"]["broken_links"], 2)  # 404 and no answer; 429 is "refuses crawlers"
        self.assertEqual(r["counts"]["redirects"], 1)
        self.assertIn("link_blocked", self.codes(r))

    def test_a_site_that_blocks_us_says_so_not_no_errors(self):
        r = self.report(page("https://acme.com/", status=403))
        self.assertEqual(r["findings"][0]["code"], "blocked")

    def test_ai_bots_blocked_and_security(self):
        r = self.report(page("http://acme.com/", https=False), robots={"GPTBot": False, "ClaudeBot": True})
        self.assertIn("ai_bots_blocked", self.codes(r))
        self.assertIn("no_https", self.codes(r))
        self.assertEqual(r["counts"]["security_findings"], 1)


class CheckLinksTests(SimpleTestCase):
    def test_head_without_redirects_and_get_when_head_refused(self):
        session = mock.Mock()
        session.head.side_effect = [mock.Mock(status_code=200), mock.Mock(status_code=405)]
        session.get.return_value = mock.Mock(status_code=301)
        with (
            mock.patch.object(sr, "guarded_session", return_value=session),
            mock.patch.object(sr.time, "sleep"),
        ):
            out = sr.check_links(["https://acme.com/a", "https://acme.com/b"])
        self.assertEqual([(c.status, c.redirected) for c in out], [(200, False), (301, True)])
        self.assertFalse(session.head.call_args.kwargs["allow_redirects"])

    def test_at_most_twenty_links(self):
        session = mock.Mock()
        session.head.return_value = mock.Mock(status_code=200)
        with (
            mock.patch.object(sr, "guarded_session", return_value=session),
            mock.patch.object(sr.time, "sleep"),
        ):
            self.assertEqual(
                len(sr.check_links([f"https://acme.com/{i}" for i in range(30)])), sr.MAX_LINK_CHECKS
            )


class SiteReportTests(SimpleTestCase):
    def test_skips_visited_pages_and_never_raises(self):
        home = page("https://acme.com/", links=["https://acme.com/about", "https://acme.com/pricing"])
        about = page("https://acme.com/about")
        with (
            mock.patch.object(sr, "check_links", return_value=[]) as checked,
            mock.patch("apps.analyzer.pipeline.sitemap_audit.fetch_robots", return_value={"allowed": {}}),
        ):
            r = sr.site_report(home, [about])
        checked.assert_called_once_with(["https://acme.com/pricing"])
        self.assertEqual(r["counts"]["pages_crawled"], 2)
        with mock.patch.object(sr, "check_links", side_effect=RuntimeError("boom")):
            self.assertIsNone(sr.site_report(home, []))
