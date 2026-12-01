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


class EngineDeadlineTests(SimpleTestCase):
    """The deadline is wall-clock: a slow engine is cut off even if its connection stays alive."""

    def test_a_slow_engine_is_cut_off_and_the_rest_come_back(self):
        import time

        from core.llm import client

        def fake_call(prompt, **kwargs):
            if "deepseek" in kwargs.get("model_override", ""):
                time.sleep(3)  # e.g. kept alive by keep-alive bytes
            return "an answer", []

        engines = {
            "gpt": {"model": "openai/gpt", "search": True},
            "deepseek": {"model": "deepseek/x", "search": True},
        }
        with (
            mock.patch.object(client, "ANSWER_ENGINES", engines),
            mock.patch.object(client, "is_available", return_value=True),
            mock.patch.object(client, "_get_openrouter_key", return_value="k"),
            mock.patch.object(client, "ask_llm_with_citations", side_effect=fake_call),
        ):
            started = time.monotonic()
            out = client.ask_answer_engines("q", engines=["gpt", "deepseek"], timeout=1)
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.5)
        self.assertEqual(out["gpt"]["text"], "an answer")
        self.assertEqual(out["deepseek"]["text"], "")  # no answer, not a miss


class MarketProfileReuseTests(SimpleTestCase):
    def test_pages_already_crawled_are_not_fetched_again(self):
        from bs4 import BeautifulSoup

        from apps.analyzer.pipeline import market_profiler as mp
        from apps.analyzer.pipeline.crawler import CrawlResult

        def page(url, body="<a href='/about'>About</a><a href='/contact'>Contact</a>"):
            html = f"<html><body>{body}</body></html>"
            return CrawlResult(
                url=url, status_code=200, html=html, soup=BeautifulSoup(html, "html.parser"), text="x"
            )

        seed = page("https://acme.com/")
        known = [page("https://acme.com/about"), page("https://acme.com/contact")]
        with (
            mock.patch.object(
                mp,
                "_pick_market_pages",
                return_value=[
                    "https://acme.com/",
                    "https://acme.com/about",
                    "https://acme.com/contact",
                    "https://acme.com/shipping",
                ],
            ),
            mock.patch.object(mp, "crawl_page", side_effect=lambda u: page(u)) as fetch,
        ):
            profile = mp.build_brand_market_profile(seed, known_pages=known)
        fetch.assert_called_once_with("https://acme.com/shipping")  # only the page not crawled yet
        self.assertEqual(len(profile["signals"]["pages_crawled"]), 4)


class ConnectionRetryTests(SimpleTestCase):
    """A connection dropped before any response never reached the provider: retry it."""

    def test_dropped_connections_are_retried_then_succeed(self):
        import requests

        from core.llm import client

        ok = mock.Mock(status_code=200)
        with (
            mock.patch.object(
                client.requests,
                "post",
                side_effect=[requests.ConnectionError("ssl eof"), requests.ConnectionError("aborted"), ok],
            ) as post,
            mock.patch.object(client.time, "sleep"),
        ):
            self.assertIs(client._post_with_connection_retry("u", {}, {}, 30), ok)
        self.assertEqual(post.call_count, 3)

    def test_gives_up_after_the_retries(self):
        import requests

        from core.llm import client

        with (
            mock.patch.object(client.requests, "post", side_effect=requests.ConnectionError("down")),
            mock.patch.object(client.time, "sleep"),
            self.assertRaises(requests.ConnectionError),
        ):
            client._post_with_connection_retry("u", {}, {}, 30)

    def test_a_timeout_is_never_retried(self):
        """After a timeout the provider may have the request: retrying could run it twice."""
        import requests

        from core.llm import client

        with mock.patch.object(client.requests, "post", side_effect=requests.Timeout("slow")) as post:
            with self.assertRaises(requests.Timeout):
                client._post_with_connection_retry("u", {}, {}, 30)
        self.assertEqual(post.call_count, 1)
