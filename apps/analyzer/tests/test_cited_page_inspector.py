"""Cited-Page Inspector: page signals, the gaps against your page, and the endpoint."""

from datetime import UTC, datetime
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from apps.analyzer.services import page_signals as ps
from apps.analyzer.services.cited_page_inspector import authority
from apps.analyzer.services.page_gaps import compare_signals
from apps.analyzer.tests.auth_helpers import signed_in
from apps.analyzer.tests.test_cited_urls import OWNER, CitedUrlsCase

NOW = datetime(2026, 12, 29, tzinfo=UTC)
CITED = "https://review-site.com/best-crm-tools"

PAGE = """
<html><head><title>10 Best CRM Tools in 2026</title>
<meta name="robots" content="index, follow">
<script type="application/ld+json">
{"@context":"https://schema.org","@graph":[
 {"@type":"Article","dateModified":"2026-12-19T10:00:00Z"},
 {"@type":["FAQPage","ItemList"]},
 {"@type":"SearchAction"}]}
</script></head><body>
<h1>Best CRM tools</h1>
<h2>Why a CRM matters?</h2><p>A crm keeps every customer conversation in one place for your sales team.</p>
<h2>HubSpot</h2><p>HubSpot is the best crm for small sales teams because it is free to start.</p>
<table><tr><td>a</td></tr></table>
<ul><li>one</li><li>two</li><li>three</li></ul>
</body></html>
"""


class SchemaAndDateTests(SimpleTestCase):
    def test_reads_types_from_a_graph_and_drops_retired_ones(self):
        types = ps.schema_types(ps.make_soup(PAGE))
        self.assertEqual(types, ["Article", "FAQPage", "ItemList", "SearchAction"])
        self.assertEqual(ps.active_schema(types), ["Article", "ItemList"])

    def test_bad_json_ld_is_skipped(self):
        soup = ps.make_soup('<script type="application/ld+json">{not json</script>')
        self.assertEqual(ps.schema_types(soup), [])

    def test_the_page_date_is_its_latest_change(self):
        date = ps.page_date(ps.make_soup(PAGE))
        self.assertEqual(date.date().isoformat(), "2026-12-19")
        self.assertEqual(ps.age_days(date, NOW), 9)

    def test_no_date_is_unknown_not_zero(self):
        self.assertIsNone(ps.page_date(ps.make_soup("<p>hi</p>")))
        self.assertIsNone(ps.age_days(None, NOW))


class FormatTests(SimpleTestCase):
    def test_formats(self):
        cases = [
            ("https://x.com/a", "10 Best CRM Tools", [], [], "listicle"),
            ("https://x.com/a", "HubSpot vs Salesforce", [], [], "comparison"),
            ("https://x.com/a", "How to choose a CRM", [], [], "guide"),
            ("https://x.com/a", "HubSpot review", [], [], "review"),
            ("https://forum.com/thread/123", "Anything", [], [], "forum"),
            ("https://x.com/pricing", "Pricing", [], ["Product"], "product"),
            ("https://x.com/about", "About us", [], [], "other"),
        ]
        for url, title, heads, types, expected in cases:
            self.assertEqual(ps.classify_format(url, title, heads, types), expected, title)


class InspectHtmlTests(SimpleTestCase):
    def test_reads_structure_and_freshness(self):
        s = ps.inspect_html(PAGE, CITED, NOW)
        self.assertEqual((s["format"], s["tables"], s["lists"], s["questions"]), ("listicle", 1, 1, 1))
        self.assertEqual((s["updated"], s["age_days"], s["noindex"]), ("2026-12-19", 9, False))
        self.assertEqual(s["schema"], ["Article", "ItemList"])
        self.assertGreater(s["words"], 20)

    def test_script_text_is_not_counted_as_served_words(self):
        html = "<p>one two three</p><script>var a = 'lots of words here to ignore';</script>"
        self.assertEqual(ps.inspect_html(html, CITED, NOW)["words"], 3)

    def test_noindex_is_flagged(self):
        html = '<meta name="robots" content="noindex"><p>x</p>'
        self.assertTrue(ps.inspect_html(html, CITED, NOW)["noindex"])


class BestSectionTests(SimpleTestCase):
    def test_picks_the_section_the_answers_lean_on(self):
        sections = ps.split_sections(ps.make_soup(PAGE))
        answers = ["HubSpot is the best crm for small sales teams because it is free to start."]
        best = ps.best_section(sections, answers)
        self.assertEqual(best["heading"], "HubSpot")

    def test_no_overlap_is_no_section(self):
        sections = ps.split_sections(ps.make_soup(PAGE))
        self.assertIsNone(ps.best_section(sections, ["completely unrelated words about gardening"]))
        self.assertIsNone(ps.best_section(sections, []))


class ChunkTests(SimpleTestCase):
    HTML = """<h2>Prices</h2><table><tr><td>HubSpot starter plan costs nothing at all</td></tr></table>
    <details><summary>Is HubSpot free?</summary><p>Yes, it is free to start.</p></details>
    <dl><dt>Who is it for?</dt><dd>Small sales teams.</dd></dl>"""

    def chunks(self):
        return ps.page_chunks(ps.make_soup(self.HTML))

    def test_tables_and_faqs_are_chunks_of_their_own(self):
        kinds = [(c.get("kind"), c["heading"]) for c in self.chunks()]
        self.assertIn(("table", "Prices"), kinds)
        self.assertIn(("faq", "Is HubSpot free?"), kinds)
        self.assertIn(("faq", "Who is it for?"), kinds)

    def test_an_answer_taken_from_a_table_points_at_the_table(self):
        best = ps.best_section(self.chunks(), ["The HubSpot starter plan costs nothing at all."])
        self.assertEqual((best["kind"], best["heading"]), ("table", "Prices"))

    def test_relevancy_is_the_share_of_topic_words_covered(self):
        self.assertEqual(ps.relevancy(self.chunks(), ["what is the best free plan"]), 100)
        self.assertEqual(ps.relevancy(self.chunks(), ["free invoicing"]), 50)
        self.assertIsNone(ps.relevancy(self.chunks(), ["what is the best"]))


class AuthorityTests(TestCase):
    LOOKUP = "apps.analyzer.services.domain_rank.fetch_domain_metrics"

    def test_a_looked_up_rank_is_kept_and_not_paid_for_twice(self):
        found = {"g2.com": {"referring_domains": 9, "backlinks": 20, "rank": 734}}
        with patch(self.LOOKUP, return_value=found) as lookup:
            self.assertEqual(authority("g2.com"), 7.3)
            self.assertEqual(authority("g2.com"), 7.3)
        lookup.assert_called_once()

    def test_a_failed_lookup_is_unknown_not_an_error(self):
        from apps.integrations.services.dataforseo import DataForSEONotConfigured

        with (
            patch(self.LOOKUP, side_effect=DataForSEONotConfigured("no key")),
            patch("apps.integrations.services.openpagerank.fetch_page_rank", return_value={"found": False}),
        ):
            self.assertIsNone(authority("g2.com"))


class GapTests(SimpleTestCase):
    def sig(self, **over):
        base = {"age_days": 10, "tables": 2, "lists": 3, "questions": 4, "schema": ["Article"], "words": 900}
        return {**base, **over}

    def test_lists_what_the_cited_page_has_and_you_do_not(self):
        yours = self.sig(age_days=400, tables=0, lists=3, questions=0, schema=[], words=100)
        names = [g["signal"] for g in compare_signals(self.sig(), yours)]
        self.assertEqual(
            names, ["Freshness", "Tables", "Question headings", "Structured data", "Text in the page source"]
        )

    def test_no_gaps_when_you_match_or_beat_it(self):
        self.assertEqual(compare_signals(self.sig(), self.sig(age_days=5)), [])


class InspectEndpointTests(CitedUrlsCase):
    def setUp(self):
        super().setUp()
        self.answer(CITED, text="HubSpot is the best crm for small sales teams because it is free to start.")
        self.url = f"/api/analyzer/runs/s/{self.run.slug}/cited-urls/inspect/"

    def get(self, **params):
        with signed_in(OWNER):
            return APIClient().get(self.url, params)

    def fake_pages(self, url):
        html = PAGE if url == CITED else "<title>Brand</title><p>short</p>"
        return {
            "signals": ps.inspect_html(html, url, NOW),
            "sections": ps.page_chunks(ps.make_soup(html)),
        }

    def test_inspects_a_cited_page_and_compares_it_with_yours(self):
        with (
            patch("apps.analyzer.services.cited_page_inspector.read_page", side_effect=self.fake_pages),
            patch(
                "apps.analyzer.services.cited_page_inspector.retrieval_access",
                return_value={"allowed": [], "blocked": []},
            ),
            patch("apps.analyzer.services.cited_page_inspector.authority", return_value=4.2),
        ):
            resp = self.get(url=CITED)
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body["signals"]["format_label"], "Listicle")
        self.assertEqual(body["influential_section"]["heading"], "HubSpot")
        self.assertEqual(body["authority"], 4.2)
        self.assertEqual(body["influential_section"]["kind"], "section")
        self.assertEqual(body["site"], {"pages": 1, "citations": 1})
        self.assertEqual(body["own_url"], "https://brand.in")
        self.assertIsNotNone(body["relevancy"])
        self.assertTrue(any(g["signal"] == "Tables" for g in body["gaps"]))

    def test_a_page_that_cannot_be_fetched_still_answers(self):
        with (
            patch("apps.analyzer.services.cited_page_inspector.read_page", return_value=None),
            patch(
                "apps.analyzer.services.cited_page_inspector.retrieval_access",
                return_value={"allowed": [], "blocked": []},
            ),
            patch("apps.analyzer.services.cited_page_inspector.authority", return_value=None),
        ):
            resp = self.get(url=CITED)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["fetched"])

    def test_a_page_the_answers_do_not_cite_is_not_fetched(self):
        with patch("apps.analyzer.services.cited_page_inspector.read_page") as read:
            resp = self.get(url="http://169.254.169.254/latest/meta-data/")
        self.assertEqual(resp.status_code, 404)
        read.assert_not_called()

    def test_the_engine_filter_narrows_to_that_engines_answers(self):
        with patch("apps.analyzer.services.cited_page_inspector.read_page") as read:
            resp = self.get(url=CITED, engine="perplexity")
        self.assertEqual(resp.status_code, 404)
        read.assert_not_called()

    def test_a_malformed_url_is_a_400(self):
        self.assertEqual(self.get(url="ftp://x").status_code, 400)
        self.assertEqual(self.get().status_code, 400)
