"""manage.py rescore_sentiment: re-read stored answers that name the brand."""

import io
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from apps.analyzer.models import AnalysisRun, PromptResult, PromptTrack
from apps.organizations.models import Organization

_CLASSIFY = "apps.analyzer.management.commands.rescore_sentiment.classify"


class RescoreTests(TestCase):
    def setUp(self):
        org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email="o@brand.in")
        self.run = AnalysisRun.objects.create(
            url="https://brand.in",
            email="o@brand.in",
            brand_name="Brand",
            organization=org,
            status="complete",
        )
        self.track = PromptTrack.objects.create(analysis_run=self.run, prompt_text="best store")
        self.named = self.answer("Brand is great", named=True)
        self.unnamed = self.answer("Somebody else", named=False)

    def answer(self, text, named, sentiment="neutral"):
        return PromptResult.objects.create(
            prompt_track=self.track,
            engine="chatgpt",
            response_text=text,
            brand_mentioned=named,
            sentiment=sentiment,
        )

    def run_command(self, *args):
        out = io.StringIO()
        call_command("rescore_sentiment", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_changes_nothing_and_asks_the_model_nothing(self):
        with patch(_CLASSIFY) as classify:
            out = self.run_command()
        classify.assert_not_called()
        self.assertIn("1 answer", out)
        self.assertIn("DRY RUN", out)
        self.named.refresh_from_db()
        self.assertEqual(self.named.sentiment, "neutral")

    def test_apply_rewrites_only_answers_that_name_the_brand(self):
        with patch(_CLASSIFY, return_value="positive") as classify:
            out = self.run_command("--apply")
        self.assertEqual(classify.call_count, 1)
        self.named.refresh_from_db()
        self.unnamed.refresh_from_db()
        self.assertEqual(self.named.sentiment, "positive")
        self.assertEqual(self.unnamed.sentiment, "neutral")
        self.assertIn("changed 1", out)

    def test_an_answer_without_a_tone_becomes_not_identified(self):
        with patch(_CLASSIFY, return_value=""):
            out = self.run_command("--apply")
        self.named.refresh_from_db()
        self.assertEqual(self.named.sentiment, "")
        self.assertIn("changed 1", out)

    def test_a_failed_call_leaves_the_stored_label_alone(self):
        with patch(_CLASSIFY, return_value=None):
            out = self.run_command("--apply")
        self.named.refresh_from_db()
        self.assertEqual(self.named.sentiment, "neutral")
        self.assertIn("kept 1", out)

    def test_limit_caps_how_many_are_read(self):
        self.answer("Brand again", named=True)
        with patch(_CLASSIFY, return_value="negative") as classify:
            self.run_command("--apply", "--limit", "1")
        self.assertEqual(classify.call_count, 1)
