"""Head keywords: the short term whose search demand stands for a long prompt.

The model is mocked. What these pin is what happens around it: which answers are
kept, that nothing the model invents can be priced, and that a failure degrades
to "no keyword" instead of raising into the analysis.
"""

from unittest.mock import patch

from django.test import SimpleTestCase

from apps.analyzer.services.prompt_keywords import (
    MAX_KEYWORD_WORDS,
    HeadKeyword,
    HeadKeywordPlan,
    head_keywords,
)

ASK = "apps.analyzer.services.prompt_keywords.ask_structured"
LONG = "What is the best customer relationship tool for a ten person marketing agency in London?"


def plan(*pairs):
    return HeadKeywordPlan(keywords=[HeadKeyword(index=i, keyword=k) for i, k in pairs])


class HeadKeywordTests(SimpleTestCase):
    def test_it_maps_each_prompt_to_its_keyword(self):
        with patch(ASK, return_value=plan((0, "CRM for agencies"))):
            out = head_keywords([LONG])
        self.assertEqual(out, {LONG: "crm for agencies"})

    def test_keywords_are_lowercased_and_trimmed(self):
        with patch(ASK, return_value=plan((0, "  Best CRM  "))):
            self.assertEqual(head_keywords([LONG]), {LONG: "best crm"})

    def test_a_keyword_that_is_still_too_long_is_dropped(self):
        too_long = " ".join(["word"] * (MAX_KEYWORD_WORDS + 1))
        with patch(ASK, return_value=plan((0, too_long))):
            self.assertEqual(head_keywords([LONG]), {})

    def test_an_index_the_model_made_up_is_ignored(self):
        with patch(ASK, return_value=plan((7, "crm"))):
            self.assertEqual(head_keywords([LONG]), {})

    def test_a_blank_keyword_is_ignored(self):
        with patch(ASK, return_value=plan((0, "   "))):
            self.assertEqual(head_keywords([LONG]), {})

    def test_the_first_answer_for_a_prompt_wins(self):
        with patch(ASK, return_value=plan((0, "crm"), (0, "sales software"))):
            self.assertEqual(head_keywords([LONG]), {LONG: "crm"})

    def test_a_failed_model_call_gives_no_keywords(self):
        with patch(ASK, return_value=None):
            self.assertEqual(head_keywords([LONG]), {})

    def test_nothing_to_ask_means_no_call(self):
        with patch(ASK) as ask:
            self.assertEqual(head_keywords([]), {})
        ask.assert_not_called()
