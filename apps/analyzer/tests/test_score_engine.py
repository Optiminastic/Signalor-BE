"""The Signalor score engine: pure rules, hand-checkable numbers."""

from django.test import SimpleTestCase

from apps.analyzer.services.score_engine import (
    LEFT_OUT_FEW_MENTIONS,
    LEFT_OUT_NO_COMPETITORS,
    LEFT_OUT_NOT_MEASURED,
    ScoreInputs,
    compute_score,
)


def inputs(**over):
    base = {
        "ai_visibility": 40.0,
        "share_of_voice": 60.0,
        "citation_share": 20.0,
        "sentiment": 70.0,
        "naming_answers": 10,
        "competitors": 3,
    }
    base.update(over)
    return ScoreInputs(**base)


class ScoreEngineTests(SimpleTestCase):
    def test_weighted_average_of_all_four(self):
        # 0.30*60 + 0.25*20 + 0.25*40 + 0.20*70 = 18 + 5 + 10 + 14 = 47
        out = compute_score(inputs())
        self.assertEqual(out["value"], 47.0)
        self.assertEqual(out["left_out"], {})

    def test_share_of_voice_left_out_without_competitors(self):
        # (0.25*20 + 0.25*40 + 0.20*70) / 0.70 = 29 / 0.7 = 41.4
        out = compute_score(inputs(competitors=0, share_of_voice=100.0))
        self.assertEqual(out["left_out"], {"share_of_voice": LEFT_OUT_NO_COMPETITORS})
        self.assertEqual(out["value"], 41.4)

    def test_sentiment_needs_three_naming_answers(self):
        out = compute_score(inputs(naming_answers=2))
        self.assertEqual(out["left_out"], {"sentiment": LEFT_OUT_FEW_MENTIONS})
        # (18 + 5 + 10) / 0.80 = 41.25 -> 41.3 (half up)
        self.assertEqual(out["value"], 41.3)
        self.assertIn("sentiment", compute_score(inputs(naming_answers=3))["used"])

    def test_missing_is_left_out_not_zero(self):
        out = compute_score(inputs(citation_share=None))
        self.assertEqual(out["left_out"], {"citation_share": LEFT_OUT_NOT_MEASURED})
        self.assertEqual(out["value"], 56.0)  # (18 + 10 + 14) / 0.75 = 56.0

    def test_nothing_measurable_is_none_never_zero(self):
        out = compute_score(ScoreInputs(None, None, None, None, naming_answers=0, competitors=0))
        self.assertIsNone(out["value"])

    def test_run_11_the_3d_store(self):
        """1 naming answer, no competitors: only visibility 1.3 and citations 1 count."""
        out = compute_score(ScoreInputs(1.3, 100.0, 1, 50, naming_answers=1, competitors=0))
        self.assertEqual(out["value"], 1.2)  # (0.325 + 0.25) / 0.5 = 1.15 -> 1.2
        self.assertEqual(set(out["left_out"]), {"share_of_voice", "sentiment"})

    def test_a_zero_that_was_measured_is_a_real_zero(self):
        out = compute_score(
            inputs(ai_visibility=0.0, share_of_voice=0.0, citation_share=0.0, naming_answers=0)
        )
        self.assertEqual(out["value"], 0.0)
        self.assertEqual(out["left_out"], {"sentiment": LEFT_OUT_FEW_MENTIONS})


class SentimentScaleTests(SimpleTestCase):
    def test_a_negative_sentiment_counts_as_zero_in_the_score(self):
        out = compute_score(inputs(sentiment=-60.0))
        self.assertEqual(out["used"]["sentiment"], 0.0)
        self.assertGreaterEqual(out["value"], 0.0)
