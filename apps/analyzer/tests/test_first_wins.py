"""First 3 off-page wins: a free peek at the buying prompts, never asked twice."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, PromptCitation, PromptResult, PromptTrack
from apps.analyzer.services import first_wins as fw
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

OWNER = "owner@brand.in"
# The lock needs a cache that remembers; the test settings use a dummy one.
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
TX = PromptTrack.SearchIntent.TRANSACTIONAL
INFO = PromptTrack.SearchIntent.INFORMATIONAL


@override_settings(CACHES=LOCMEM)
class FirstWinsCase(TestCase):
    def setUp(self):
        cache.clear()
        org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://brand.in", email=OWNER, brand_name="Brand", organization=org, status="complete"
        )

    def track(self, text, intent=TX, score=0.0):
        return PromptTrack.objects.create(analysis_run=self.run, prompt_text=text, intent=intent, score=score)

    def answer(self, track, engine, text="an answer", cites=()):
        result = PromptResult.objects.create(prompt_track=track, engine=engine, response_text=text)
        for domain in cites:
            PromptCitation.objects.create(prompt_result=result, url=f"https://{domain}/x", domain=domain)
        return result


class PickPromptsTests(FirstWinsCase):
    def test_takes_the_top_three_buying_prompts_by_score(self):
        for i, score in enumerate([5, 9, 1, 7]):
            self.track(f"buy {i}", score=score)
        self.track("learn", intent=INFO, score=99)
        picks = fw.buying_prompts(self.run)
        self.assertEqual([t.prompt_text for t in picks], ["buy 1", "buy 3", "buy 0"])

    def test_fills_with_other_prompts_when_there_are_fewer_than_three(self):
        self.track("buy", score=1)
        self.track("learn a", intent=INFO, score=5)
        self.track("learn b", intent=INFO, score=3)
        self.track("learn c", intent=INFO, score=2)
        picks = fw.buying_prompts(self.run)
        self.assertEqual([t.prompt_text for t in picks], ["buy", "learn a", "learn b"])

    def test_ignores_deleted_prompts(self):
        gone = self.track("gone")
        PromptTrack.objects.filter(pk=gone.pk).update(deleted_at="2026-01-01T00:00:00Z")
        self.assertEqual(fw.buying_prompts(self.run), [])


class RunPeekTests(FirstWinsCase):
    def test_asks_only_the_engines_that_have_not_answered(self):
        done = self.track("done")
        self.answer(done, "perplexity")
        self.answer(done, "chatgpt")
        half = self.track("half")
        self.answer(half, "chatgpt")
        fresh = self.track("fresh")
        with patch.object(fw, "_ask") as ask:
            fw.run_peek(self.run)
        asked = {call.args[1].prompt_text: call.args[2] for call in ask.call_args_list}
        self.assertEqual(asked, {"half": ["perplexity"], "fresh": ["perplexity", "chatgpt"]})
        self.assertNotIn(done.prompt_text, asked)

    def test_an_empty_answer_is_an_outage_and_is_asked_again(self):
        track = self.track("t")
        self.answer(track, "perplexity", text="")
        self.answer(track, "chatgpt")
        with patch.object(fw, "_ask") as ask:
            fw.run_peek(self.run)
        self.assertEqual(ask.call_args.args[2], ["perplexity"])

    def test_one_prompt_failing_does_not_stop_the_others(self):
        self.track("a", score=3)
        self.track("b", score=2)
        with patch.object(fw, "_ask", side_effect=[RuntimeError("down"), None]) as ask:
            fw.run_peek(self.run)
        self.assertEqual(ask.call_count, 2)

    def test_a_second_peek_does_not_start_while_one_is_running(self):
        with patch("apps.analyzer.services.first_wins.threading.Thread") as thread:
            self.assertTrue(fw.start_peek(self.run))
            self.assertFalse(fw.start_peek(self.run))
        thread.return_value.start.assert_called_once()


class StateTests(FirstWinsCase):
    def test_empty_with_no_prompts(self):
        self.assertEqual(fw.peek_state(self.run)["status"], "empty")

    def test_ready_and_lists_the_sites_cited_instead_of_you(self):
        track = self.track("buy")
        self.answer(track, "perplexity", cites=["g2.com"])
        self.answer(track, "chatgpt", cites=["g2.com", "forbes.com"])
        with patch("apps.analyzer.services.citation_gaps._verify_all"):
            state = fw.peek_state(self.run)
        self.assertEqual(state["status"], "ready")
        self.assertEqual([w["domain"] for w in state["wins"]][0], "g2.com")
        self.assertEqual(state["prompts"][0]["answered_by"], ["chatgpt", "perplexity"])

    def test_partial_when_an_engine_is_missing_and_running_while_locked(self):
        track = self.track("buy")
        self.answer(track, "chatgpt")
        self.assertEqual(fw.peek_state(self.run)["status"], "partial")
        cache.set(fw._lock_key(self.run), 1, 60)
        self.assertEqual(fw.peek_state(self.run)["status"], "running")

    def test_no_wins_before_any_answer(self):
        self.track("buy")
        self.assertEqual(fw.peek_state(self.run)["wins"], [])


class EndpointTests(FirstWinsCase):
    def url(self):
        return f"/api/analyzer/runs/s/{self.run.slug}/first-wins/"

    def test_post_starts_the_peek_and_get_reports_it(self):
        self.track("buy")
        with signed_in(OWNER), patch("apps.analyzer.services.first_wins.threading.Thread"):
            posted = APIClient().post(self.url())
            got = APIClient().get(self.url())
        self.assertEqual(posted.status_code, 202)
        self.assertEqual(posted.json()["status"], "running")
        self.assertEqual(got.status_code, 200)

    def test_a_stranger_gets_a_404_and_nothing_is_asked(self):
        self.track("buy")
        with signed_in("stranger@other.com"), patch("apps.analyzer.services.first_wins.start_peek") as start:
            resp = APIClient().post(self.url())
        self.assertEqual(resp.status_code, 404)
        start.assert_not_called()
