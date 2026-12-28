"""The chat prompt keeps its fixed rules first, so the provider can reuse them between messages."""

from __future__ import annotations

import json
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.growth_agent.services.chat import prompt
from core.llm import client

TOOLS = [{"type": "function", "function": {"name": "a"}}, {"type": "function", "function": {"name": "b"}}]


class _Response:
    status_code = 200
    text = ""

    @staticmethod
    def json() -> dict:
        return {"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {}}


def _sent(system: str, provider: str = "sonnet") -> dict:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": "hi"}]
    with (
        patch.object(client, "_get_openrouter_key", return_value="test"),
        patch.object(client.requests, "post", return_value=_Response()) as post,
    ):
        client.ask_llm_with_tools(messages, TOOLS, preferred_provider=provider)
    return post.call_args.kwargs["json"]


class PromptOrderTests(SimpleTestCase):
    def test_nothing_that_varies_sits_in_the_fixed_rules(self):
        fixed, _, live = prompt.SYSTEM_PROMPT.partition(client.CACHE_BREAK)
        self.assertNotIn("{", fixed)
        for name in ("brand", "url", "today", "status", "stage", "brand_context", "memory", "dashboard"):
            self.assertIn("{" + name + "}", live)


class CacheBreakTests(SimpleTestCase):
    def test_the_fixed_part_is_cached_on_its_own(self):
        payload = _sent(f"rules{client.CACHE_BREAK}live")
        blocks = payload["messages"][0]["content"]
        self.assertEqual([b["text"].strip() for b in blocks], ["rules", "live"])
        self.assertTrue(all("cache_control" in b for b in blocks))
        # Anthropic rejects a request with more than four breakpoints.
        self.assertEqual(json.dumps(payload).count("cache_control"), 4)

    def test_the_marker_is_never_sent(self):
        others = [k for k, v in client.MODELS.items() if not v.startswith("anthropic/")]
        for provider in ["sonnet", *others[:1]]:
            self.assertNotIn("cache-break", json.dumps(_sent(f"rules{client.CACHE_BREAK}live", provider)))

    def test_a_prompt_without_the_marker_is_sent_as_before(self):
        self.assertEqual(len(_sent("rules")["messages"][0]["content"]), 1)
