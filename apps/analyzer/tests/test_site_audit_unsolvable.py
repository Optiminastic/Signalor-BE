"""A Site Audit finding nobody can act on is not made into an action.

SiteOne reports some issues as a sentence and a count ("62 page(s) without a main
landmark") with no list of pages. The generic fix text says "open the affected pages
listed below", so an action built from it points at nothing and can never be completed.
"""

from django.test import SimpleTestCase

from apps.analyzer.site_audit import mapping


def _job(*, siteone=None, codoseo_pages=None, lighthouse=None) -> dict:
    job: dict = {}
    if siteone is not None:
        job["siteone"] = {"status": "done", "findings": siteone}
    if codoseo_pages is not None:
        job["codoseo"] = {"status": "done", "checks": {}, "pages": codoseo_pages}
    if lighthouse is not None:
        job["lighthouse"] = {"status": "done", "failed": lighthouse}
    return job


def _codes(job: dict) -> dict[str, dict]:
    return {r["finding_code"]: r for r in mapping.recommendations(job)}


LANDMARK = {
    "aplCode": "accessibility-main",
    "status": "WARNING",
    "text": "62 page(s) without a main landmark",
}


class PageCountWithoutPagesTests(SimpleTestCase):
    def test_a_count_only_finding_the_catalogue_does_not_know_is_not_an_action(self):
        self.assertEqual(_codes(_job(siteone=[LANDMARK])), {})

    def test_a_catalogue_kind_without_pages_stays(self):
        brotli = {
            "aplCode": "brotli",
            "status": "WARNING",
            "text": "45 page(s) do not support Brotli compression.",
        }
        self.assertIn("sa:compression_missing", _codes(_job(siteone=[brotli])))

    def test_site_wide_catalogue_kinds_stay(self):
        headers = {"aplCode": "security-x", "status": "CRITICAL", "text": "Security headers are missing"}
        self.assertTrue(any(code.startswith("sa:") for code in _codes(_job(siteone=[headers]))))

    def test_a_finding_with_pages_stays_even_when_the_catalogue_does_not_know_it(self):
        lighthouse = [{"id": "widget-x", "title": "Widget is odd", "pages": ["https://x.com/a"]}]
        recs = _codes(_job(lighthouse=lighthouse))
        self.assertEqual(recs["sa:lighthouse:widget-x"]["affected_pages"], ["https://x.com/a"])

    def test_a_finding_with_its_own_fix_text_stays_without_pages(self):
        lighthouse = [{"id": "csp", "title": "No CSP header", "fix": "Add a Content-Security-Policy header."}]
        self.assertIn("sa:lighthouse:csp", _codes(_job(lighthouse=lighthouse)))

    def test_a_finding_with_example_lines_stays_without_pages(self):
        lighthouse = [{"id": "tap", "title": "Tap targets too small", "examples": ["Button 'Buy' is 20px"]}]
        self.assertIn("sa:lighthouse:tap", _codes(_job(lighthouse=lighthouse)))


def _page(url: str, **fields) -> dict:
    return {"url": url, "status": 200, "title": "T", "meta_description": "D", "h1": ["H"], **fields}


class CountClaimTheCrawlDoesNotShowTests(SimpleTestCase):
    """SiteOne says "N pages lack X"; CodoSEO's crawl finished and no page lacks it."""

    NO_H1 = {"aplCode": "h1-none", "status": "WARNING", "text": "5 page(s) without <h1> heading"}

    def test_the_claim_is_dropped_when_the_finished_crawl_shows_no_such_page(self):
        job = _job(siteone=[self.NO_H1], codoseo_pages=[_page("https://x.com/a")])
        self.assertNotIn("sa:h1_missing", _codes(job))

    def test_the_claim_gets_the_pages_the_crawl_does_show(self):
        job = _job(
            siteone=[self.NO_H1], codoseo_pages=[_page("https://x.com/a", h1=[]), _page("https://x.com/b")]
        )
        self.assertEqual(_codes(job)["sa:h1_missing"]["affected_pages"], ["https://x.com/a"])

    def test_the_claim_stays_when_the_crawl_loaded_no_page_to_check_it_against(self):
        job = _job(siteone=[self.NO_H1], codoseo_pages=[_page("https://x.com/gone", status=404, h1=[])])
        self.assertIn("sa:h1_missing", _codes(job))

    def test_the_claim_stays_when_there_is_no_finished_crawl_to_check_it_against(self):
        self.assertIn("sa:h1_missing", _codes(_job(siteone=[self.NO_H1])))
        unfinished = _job(siteone=[self.NO_H1])
        unfinished["codoseo"] = {"status": "running", "checks": {}, "pages": []}
        self.assertIn("sa:h1_missing", _codes(unfinished))
