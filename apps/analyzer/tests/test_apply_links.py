"""Accepted internal links go into the page body as real links, safely."""

from unittest.mock import patch

from django.test import SimpleTestCase

from apps.analyzer.services import content_optimisation as co

NEW = "Shop personalized Christmas gifts, made to order."


class CleanLinksTests(SimpleTestCase):
    def test_keeps_same_site_paths_whose_anchor_is_in_the_text(self):
        raw = [
            {"text": "Christmas gifts", "path": "/collections/christmas"},
            {"text": "Christmas gifts", "path": "https://evil.example/x"},
            {"text": "Christmas gifts", "path": "//evil.example/x"},
            {"text": "Christmas gifts", "path": "javascript:alert(1)"},
            {"text": "Christmas gifts", "path": '/x" onmouseover="y'},
            {"text": "not in the text", "path": "/faq"},
            "junk",
        ]
        self.assertEqual(
            co.clean_links(raw, NEW), [{"text": "Christmas gifts", "path": "/collections/christmas"}]
        )

    def test_anything_but_a_list_means_no_links(self):
        self.assertEqual(co.clean_links({"text": "x"}, NEW), [])
        self.assertEqual(co.clean_links(None, NEW), [])


class LinkedHtmlTests(SimpleTestCase):
    def test_wraps_the_first_anchor_and_escapes_the_rest(self):
        out, added = co.linked_html(
            "Fish & chips <b> and Christmas gifts", [{"text": "Christmas gifts", "path": "/c"}]
        )
        self.assertEqual(out, 'Fish &amp; chips &lt;b&gt; and <a href="/c">Christmas gifts</a>')
        self.assertEqual(added, 1)

    def test_does_not_nest_a_link_inside_another(self):
        links = [{"text": "Christmas gifts", "path": "/a"}, {"text": "gifts", "path": "/b"}]
        out, added = co.linked_html("Christmas gifts", links)
        self.assertEqual(out, '<a href="/a">Christmas gifts</a>')
        self.assertEqual(added, 1)


class ApplyWithLinksTests(SimpleTestCase):
    BODY = "<p>Shop Christmas gifts, made to order.</p>"

    def _apply(self, links):
        saved = {}

        def save(_run, _url, fields):
            saved.update(fields)
            return {"saved": ["body_html"], "failed": []}

        with (
            patch.object(co, "fetch_page_fields", return_value={"body_html": self.BODY}),
            patch.object(co, "save_page_edits", side_effect=save),
        ):
            result = co.apply_element_edit(None, "https://shop.example/", "Shop Christmas gifts, made to order.", NEW, links)
        return result, saved["body_html"]

    def test_inserts_the_link_into_the_page_body(self):
        result, body = self._apply([{"text": "Christmas gifts", "path": "/collections/christmas"}])
        self.assertIn('<a href="/collections/christmas">Christmas gifts</a>', body)
        self.assertEqual(result["links_added"], 1)

    def test_without_links_the_text_goes_in_as_before(self):
        result, body = self._apply(None)
        self.assertEqual(body, f"<p>{NEW}</p>")
        self.assertEqual(result["links_added"], 0)
