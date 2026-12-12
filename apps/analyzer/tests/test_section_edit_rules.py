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


class NewWordsAndQuotesTests(SimpleTestCase):
    def test_rewording_with_words_already_there_adds_nothing(self):
        line = block("Order by 16 Dec with priority (Express) dispatch to get it before Christmas.")
        same = [{"kind": "text", "text": "Order with "}, {"kind": "primary", "text": "express dispatch"}]
        self.assertFalse(
            keep_edit(
                line, "Order by 16 Dec with priority express dispatch before Christmas.", same, line["text"]
            )
        )

    def test_a_link_always_counts(self):
        line = block("Browse our Christmas gifts for the whole family this season.")
        link = [{"kind": "link", "text": "Christmas gifts", "path": "/collections/christmas-gifts"}]
        self.assertTrue(keep_edit(line, line["text"], link, line["text"]))

    def test_review_sections_are_customers_words(self):
        from apps.analyzer.services.section_edit_rules import is_quote_section

        for heading in ("What our customers say", "Reviews", "Testimonials", "Loved by 10,000 couples"):
            self.assertTrue(is_quote_section(heading), heading)
        self.assertFalse(is_quote_section("How your gift gets made"))


class StuffingTests(SimpleTestCase):
    def test_review_counts_are_locked(self):
        self.assertTrue(is_locked(block("(591) 591 total reviews")))

    def test_a_phrase_is_used_at_most_twice_per_page(self):
        from apps.analyzer.services.section_edit_rules import overused

        uses: dict[str, int] = {}
        phrase = [{"kind": "primary", "text": "Customized 3D printed"}]
        self.assertFalse(overused(phrase, uses))
        self.assertFalse(overused(phrase, uses))
        self.assertTrue(overused(phrase, uses))
        with_link = [*phrase, {"kind": "link", "text": "gifts", "path": "/gifts"}]
        self.assertFalse(overused(with_link, uses))
