"""Sentiment of an AI answer toward the brand: read by a model, never guessed from keywords.

The model call is mocked. The old keyword check labelled almost everything neutral
(so the Sentiment card sat at 50) and misread negation ("wouldn't recommend X").
"""

from unittest.mock import patch

from django.test import SimpleTestCase

from apps.analyzer.pipeline import answer_sentiment as mod
from apps.analyzer.pipeline.answer_sentiment import SentimentVerdict, classify, sentiment_for
from apps.analyzer.prompts import render

_ASK = "core.llm.structured.ask_structured"
ANSWER = "For 3D printing, Acme is solid, but I wouldn't recommend Globex."


class ClassifyTests(SimpleTestCase):
    def test_returns_the_models_label(self):
        with patch(_ASK, return_value=SentimentVerdict(sentiment="positive", reason="praised")):
            self.assertEqual(classify(ANSWER, "Acme", ["acme"]), "positive")

    def test_the_model_is_asked_about_this_brand_on_the_cheap_tier(self):
        with patch(_ASK, return_value=SentimentVerdict(sentiment="neutral")) as ask:
            classify(ANSWER, "Acme", ["acme", "acme 3d"])
        prompt = ask.call_args.args[0]
        self.assertIn("Acme", prompt)
        self.assertIn(ANSWER, prompt)
        self.assertEqual(ask.call_args.kwargs["tier"], "cheap")
        self.assertEqual(ask.call_args.kwargs["temperature"], 0.0)

    def test_a_failed_call_gives_no_label(self):
        with patch(_ASK, return_value=None):
            self.assertIsNone(classify(ANSWER, "Acme", ["acme"]))

    def test_an_answer_without_a_tone_is_not_identified(self):
        with patch(_ASK, return_value=SentimentVerdict(sentiment="not_identified")):
            self.assertEqual(classify(ANSWER, "Acme", ["acme"]), mod.NOT_IDENTIFIED)

    def test_an_empty_answer_is_never_sent_to_the_model(self):
        with patch(_ASK) as ask:
            self.assertIsNone(classify("   ", "Acme", ["acme"]))
        ask.assert_not_called()

    def test_a_label_outside_the_four_is_rejected(self):
        with self.assertRaises(ValueError):
            SentimentVerdict(sentiment="ecstatic")


class SavedLabelTests(SimpleTestCase):
    def test_the_model_label_wins(self):
        with patch(_ASK, return_value=SentimentVerdict(sentiment="negative")):
            self.assertEqual(sentiment_for(ANSWER, "Acme", ["acme"]), "negative")

    def test_when_the_model_fails_the_tone_is_not_identified(self):
        with patch(_ASK, return_value=None):
            self.assertEqual(sentiment_for(ANSWER, "Acme", ["acme"]), mod.NOT_IDENTIFIED)

    def test_when_the_model_raises_the_tone_is_not_identified(self):
        with patch(_ASK, side_effect=RuntimeError("provider down")):
            self.assertEqual(sentiment_for(ANSWER, "Acme", ["acme"]), mod.NOT_IDENTIFIED)


class TemplateTests(SimpleTestCase):
    def test_it_judges_only_what_is_said_about_the_brand(self):
        text = render("answer_sentiment", brand_name="Acme", aliases="acme, acme 3d", answer=ANSWER)
        self.assertIn("Acme", text)
        self.assertIn(ANSWER, text)
        self.assertIn("competitor", text.lower())

    def test_it_is_registered(self):
        self.assertIn("answer_sentiment", mod.PROMPT_NAME)
