"""The writer's Markdown as WordPress HTML: only its own format, never raw markup.

Run: python manage.py test apps.analyzer.tests.test_content_html --settings=config.settings.test
"""

from django.test import SimpleTestCase

from apps.analyzer.services.content_html import draft_html


class DraftHtmlTests(SimpleTestCase):
    def test_headings_get_anchor_ids_so_the_contents_links_work(self):
        html = draft_html("## Why prints fade?\n\n### Sun and heat")
        self.assertIn('<h2 id="why-prints-fade">Why prints fade?</h2>', html)
        self.assertIn('<h3 id="sun-and-heat">Sun and heat</h3>', html)

    def test_paragraphs_and_lists(self):
        html = draft_html("First line.\n\n- one\n- two\n\nLast.")
        self.assertIn("<p>First line.</p>", html)
        self.assertIn("<ul><li>one</li><li>two</li></ul>", html)
        self.assertIn("<p>Last.</p>", html)

    def test_bold_and_links(self):
        html = draft_html("Read **this** at [our guide](https://acme.example/guide) or [below](#faq).")
        self.assertIn("<strong>this</strong>", html)
        self.assertIn('<a href="https://acme.example/guide">our guide</a>', html)
        self.assertIn('<a href="#faq">below</a>', html)

    def test_raw_markup_is_escaped(self):
        html = draft_html("A <script>alert(1)</script> & **<b>x</b>**")
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&amp;", html)
        self.assertIn("<strong>&lt;b&gt;x&lt;/b&gt;</strong>", html)

    def test_unsafe_link_targets_are_dropped(self):
        html = draft_html("[click](javascript:alert(1))")
        self.assertNotIn("javascript:", html)
        self.assertIn("click", html)

    def test_empty_markdown_is_empty_html(self):
        self.assertEqual(draft_html("  \n "), "")
