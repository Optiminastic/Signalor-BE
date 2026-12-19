"""Article voice: finds stock-AI tells and polishes only the prose, never facts or structure."""

from unittest import mock

from django.test import SimpleTestCase

from apps.analyzer.services import article_voice
from apps.analyzer.services.article_render import StudioDraft, StudioSection
from apps.analyzer.services.content_page import Funnel
from apps.growth_agent.services.execution.article import FaqItem

VARIED = (
    "We print every gift to order. Most orders leave our Pune workshop within three days, and "
    "we send a free design preview before anything is printed. Need it sooner? Pick Express at "
    "checkout and it ships the next working day. Name planks start at Rs. 499."
)
STOCK = (
    "In today's fast-paced world, personalised gifts play a crucial role. Let's delve into the options. "
    "It's worth noting that our seamless process — from design to delivery — is a game-changer."
)


def _article(body: str, link: str = "[our planks](https://shop.example/collections/name-planks)") -> StudioDraft:
    return StudioDraft(
        title="Personalised gifts",
        meta_description="Meta.",
        answer="Order by 16 December.",
        introduction="Intro text.",
        primary_keyword="personalised gifts",
        funnel=Funnel(awareness=50, evaluation=30, decision=20),
        key_takeaways=["Order early"],
        conclusion=f"See {link}.",
        sections=[StudioSection(heading="Why us", paragraphs=[body])],
        faq=[FaqItem(question="How fast?", answer="Three days.")],
    )


class CheckerTests(SimpleTestCase):
    def test_finds_stock_phrases_and_dashes(self):
        issues = article_voice.voice_issues(_article(STOCK))
        self.assertIn("in today's fast-paced world", issues[0])
        self.assertIn("delve into", issues[0])
        self.assertTrue(any("em dash" in i for i in issues))

    def test_specific_varied_copy_passes(self):
        self.assertEqual(article_voice.voice_issues(_article(VARIED)), [])

    def test_flags_sentences_that_are_all_the_same_length(self):
        flat = " ".join(["Our team prints each gift with care."] * 14)
        self.assertTrue(any("same length" in i for i in article_voice.voice_issues(_article(flat))))

    def test_does_not_match_inside_other_words(self):
        self.assertEqual(article_voice.stock_phrases("The robustness test unleashed nothing."), [])


class PolishTests(SimpleTestCase):
    def _polish(self, reply):
        with mock.patch.object(article_voice, "ask_structured", return_value=reply) as ask:
            out, note = article_voice.polish(_article(STOCK), "English", None)
        return out, note, ask

    def test_clean_article_is_not_sent_for_polish(self):
        with mock.patch.object(article_voice, "ask_structured") as ask:
            out, note = article_voice.polish(_article(VARIED), "English", None)
        ask.assert_not_called()
        self.assertEqual(note, {"issues_found": 0, "polished": False, "issues_left": 0})

    def test_polish_replaces_prose_but_keeps_fixed_fields(self):
        reply = _article(VARIED)
        reply.title, reply.key_takeaways = "Changed title", ["Changed"]
        out, note, ask = self._polish(reply)
        self.assertIn("Never invent", ask.call_args.args[0])
        self.assertEqual(out.sections[0].paragraphs, [VARIED])
        self.assertEqual((out.title, out.key_takeaways), ("Personalised gifts", ["Order early"]))
        self.assertEqual(note, {"issues_found": 2, "polished": True, "issues_left": 0})

    def test_polish_that_changes_a_heading_or_link_is_thrown_away(self):
        moved = _article(VARIED)
        moved.sections[0].heading = "New heading"
        self.assertEqual(self._polish(moved)[0].sections[0].paragraphs, [STOCK])
        relinked = _article(VARIED, link="[our planks](https://shop.example/somewhere-else)")
        out, note, _ = self._polish(relinked)
        self.assertEqual(out.sections[0].paragraphs, [STOCK])
        self.assertFalse(note["polished"])

    def test_no_reply_keeps_the_original(self):
        out, note, _ = self._polish(None)
        self.assertEqual(out.sections[0].paragraphs, [STOCK])
        self.assertFalse(note["polished"])
