"""ask_llm(cache=...) integration with the response cache (Epic 7)."""

from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from core.llm import client as llm

_CALL = "core.llm.client.ask_llm_with_citations"
_LOOKUP = "apps.analyzer.pipeline.response_cache.lookup"
_STORE = "apps.analyzer.pipeline.response_cache.store"


class CacheKeyTests(SimpleTestCase):
    def test_system_prompt_is_part_of_the_cache_key(self):
        # Two brands can share a user prompt but differ by brand card -> must not collide.
        a = llm._cache_prompt_key("same", "BRAND CARD A")
        b = llm._cache_prompt_key("same", "BRAND CARD B")
        self.assertNotEqual(a, b)

    def test_model_key_separates_routing_and_params(self):
        self.assertNotEqual(
            llm._cache_model_key(None, "cheap", 0.0, 1200),
            llm._cache_model_key(None, "strong", 0.0, 1200),
        )
        self.assertNotEqual(
            llm._cache_model_key(None, "cheap", 0.0, 1200),
            llm._cache_model_key(None, "cheap", 0.7, 1200),
        )


class AskLlmCacheTests(TestCase):
    def test_cache_off_by_default_never_touches_cache(self):
        with (
            patch(_CALL, return_value=("fresh", [])) as mock_call,
            patch(_LOOKUP) as ml,
            patch(_STORE) as ms,
        ):
            out = llm.ask_llm("p", purpose="x")
        self.assertEqual(out, "fresh")
        mock_call.assert_called_once()
        ml.assert_not_called()
        ms.assert_not_called()

    def test_cache_miss_calls_llm_and_stores(self):
        with (
            patch(_CALL, return_value=("fresh", [])) as mock_call,
            patch(_LOOKUP, return_value=None),
            patch(_STORE) as ms,
        ):
            out = llm.ask_llm("p", purpose="x", cache=True)
        self.assertEqual(out, "fresh")
        mock_call.assert_called_once()
        ms.assert_called_once()

    def test_cache_hit_skips_the_llm_entirely(self):
        with (
            patch(_CALL) as mock_call,
            patch(_LOOKUP, return_value="cached"),
            patch(_STORE) as ms,
        ):
            out = llm.ask_llm("p", purpose="x", cache=True)
        self.assertEqual(out, "cached")
        mock_call.assert_not_called()  # the whole point: no LLM call, no cost
        ms.assert_not_called()

    def test_empty_response_is_not_stored(self):
        with patch(_CALL, return_value=("", [])), patch(_LOOKUP, return_value=None), patch(_STORE) as ms:
            llm.ask_llm("p", purpose="x", cache=True)
        ms.assert_not_called()


class CacheAcceptTests(TestCase):
    """An unusable answer must never be replayed from, or written to, the cache.

    Regression: an empty prompt list was cached for signalor.ai, so every later
    onboarding of that site got no prompts for a week.
    """

    def test_unusable_cached_answer_is_replaced_by_a_fresh_call(self):
        with (
            patch(_CALL, return_value=('["fresh"]', [])) as mock_call,
            patch(_LOOKUP, return_value="[]"),
            patch(_STORE) as ms,
        ):
            out = llm.ask_llm("p", purpose="x", cache=True, cache_accept=lambda t: t != "[]")
        self.assertEqual(out, '["fresh"]')
        mock_call.assert_called_once()
        ms.assert_called_once()
        self.assertEqual(ms.call_args.args[1], '["fresh"]')

    def test_unusable_fresh_answer_is_not_stored(self):
        with patch(_CALL, return_value=("[]", [])), patch(_LOOKUP, return_value=None), patch(_STORE) as ms:
            out = llm.ask_llm("p", purpose="x", cache=True, cache_accept=lambda t: t != "[]")
        self.assertEqual(out, "[]")
        ms.assert_not_called()

    def test_usable_cached_answer_is_still_served(self):
        with patch(_CALL) as mock_call, patch(_LOOKUP, return_value='["ok"]'), patch(_STORE):
            out = llm.ask_llm("p", purpose="x", cache=True, cache_accept=lambda t: t != "[]")
        self.assertEqual(out, '["ok"]')
        mock_call.assert_not_called()


class StructuredPromptCacheTests(TestCase):
    def test_cached_empty_prompt_list_is_ignored_and_overwritten(self):
        from apps.analyzer.pipeline.schemas import PromptList
        from core.llm.structured import ask_structured

        fresh = '["How do I track my brand in AI answers?"]'
        with (
            patch(_CALL, return_value=(fresh, [])) as mock_call,
            patch(_LOOKUP, return_value="[]"),
            patch(_STORE) as ms,
        ):
            result = ask_structured("p", PromptList, purpose="Generate Brand Prompts", cache=True)
        self.assertEqual(result.root, ["How do I track my brand in AI answers?"])
        mock_call.assert_called_once()
        self.assertEqual(ms.call_args.args[1], fresh)


class PromptListSchemaTests(SimpleTestCase):
    def test_empty_or_blank_lists_are_rejected(self):
        from pydantic import ValidationError

        from apps.analyzer.pipeline.schemas import PromptList

        for value in ([], ["", "   "]):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                PromptList.model_validate(value)

    def test_blank_entries_are_dropped_and_text_trimmed(self):
        from apps.analyzer.pipeline.schemas import PromptList

        self.assertEqual(PromptList.model_validate(["  a  ", "", "b"]).root, ["a", "b"])
