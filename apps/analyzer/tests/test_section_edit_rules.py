"""Which Page Enhancer rewrites are kept: locked lines, new numbers, empty and bloated edits.

Run: python manage.py test apps.analyzer.tests.test_section_edit_rules --settings=config.settings.test
"""

from django.test import SimpleTestCase

from apps.analyzer.services.section_edit_rules import adds_numbers, is_locked, keep_edit

ADDED = [{"kind": "text", "text": "Gifts "}, {"kind": "primary", "text": "personalized name planks"}]
PLAIN = [{"kind": "text", "text": "Gifts for every occasion"}]


def block(text: str, tag: str = "p") -> dict:
    return {"index": 0, "tag": tag, "text": text}


class LockedLineTests(SimpleTestCase):
    def test_prices_ratings_buttons_and_short_labels_are_locked(self):
        for text in ("Regular price Rs. 599", "₹1,999", "4.98 / 5.0 (120 reviews)", "Buy now", "Moon lamps"):
            self.assertTrue(is_locked(block(text)), text)

    def test_sentences_and_headings_are_editable(self):
        self.assertFalse(is_locked(block("Choose your colours and type the names exactly as you want them.")))
        self.assertFalse(is_locked(block("Gift ideas", tag="h2")))


class KeepEditTests(SimpleTestCase):
    def setUp(self):
        self.line = block("Choose your colours and type the names exactly as you want them printed.")

    def test_keeps_a_useful_rewrite(self):
        proposed = "Choose your colours and type the names for your personalized name planks."
        self.assertTrue(keep_edit(self.line, proposed, ADDED, self.line["text"]))

    def test_drops_rewrites_that_add_nothing(self):
        self.assertFalse(keep_edit(self.line, "Pick your colours and names.", PLAIN, self.line["text"]))

    def test_drops_invented_numbers_but_allows_numbers_already_on_the_page(self):
        self.assertTrue(adds_numbers("Fast dispatch.", "Dispatch in 2 days.", "Ships fast."))
        self.assertFalse(
            adds_numbers("Fast dispatch.", "Dispatch in 1-3 days.", "Express dispatch in 1-3 days")
        )

    def test_drops_bloated_rewrites(self):
        proposed = self.line["text"] + " " + "personalized name planks and gifts " * 6
        self.assertFalse(keep_edit(self.line, proposed, ADDED, self.line["text"]))

    def test_drops_rewrites_of_locked_lines(self):
        self.assertFalse(keep_edit(block("Sale price Rs. 599"), "Personalized name planks", ADDED, ""))
