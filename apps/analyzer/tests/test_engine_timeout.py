"""Analysis speed (pipeline plan, step 2a): a slow engine is cut off, not waited for."""

from unittest import mock

from django.test import SimpleTestCase, override_settings

from apps.analyzer.pipeline import prompt_tracker


def _answers(text_by_engine):
    return {k: {"text": v, "citations": [], "model": k} for k, v in text_by_engine.items()}


class EngineTimeoutTests(SimpleTestCase):
    @override_settings(PROMPT_ENGINE_TIMEOUT_SEC=30)
    def test_prompt_tracking_passes_the_engine_time_limit(self):
        with mock.patch(
            "core.llm.client.ask_answer_engines", return_value=_answers({"gpt": "Acme is great"})
        ) as ask:
            prompt_tracker.fire_prompt_across_engines(
                "best tools", "Acme", "https://acme.com", runs=1, allowed_engines=["chatgpt"]
            )
        self.assertEqual(ask.call_args.kwargs["timeout"], 30)

    @override_settings(PROMPT_ENGINE_TIMEOUT_SEC=12)
    def test_the_limit_is_a_setting(self):
        self.assertEqual(prompt_tracker._engine_timeout(), 12)

    def test_an_engine_that_timed_out_is_no_answer_not_a_miss(self):
        """ask_answer_engines returns "" for a timed-out engine (allow_fallback=False)."""
        with mock.patch(
            "core.llm.client.ask_answer_engines",
            return_value=_answers({"gpt": "Acme is the best", "deepseek": ""}),
        ):
            results = prompt_tracker.fire_prompt_across_engines(
                "best tools", "Acme", "https://acme.com", runs=1, allowed_engines=["chatgpt", "deepseek"]
            )
        by_engine = {r["engine"]: r for r in results}
        self.assertTrue(by_engine["chatgpt"]["brand_mentioned"])
        self.assertFalse(by_engine["deepseek"]["brand_mentioned"])
        self.assertEqual(by_engine["deepseek"]["response_text"], "")  # stored as no answer
