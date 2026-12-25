"""Citation changes: the analysis shown against the one before (GET runs/s/<slug>/citations/)."""

from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, PromptCitation, PromptResult, PromptTrack
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

OWNER = "owner@brand.in"


class PreviousAnalysisTests(TestCase):
    def setUp(self):
        cache.clear()
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.old = self.make_run(days_ago=10)
        self.new = self.make_run(days_ago=1)

    def make_run(self, days_ago):
        run = AnalysisRun.objects.create(
            url="https://brand.in", email=OWNER, brand_name="Brand", organization=self.org, status="complete"
        )
        AnalysisRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(days=days_ago))
        run.refresh_from_db()
        return run

    def answer(self, track, *domains, days_ago, engine="chatgpt"):
        r = PromptResult.objects.create(prompt_track=track, engine=engine, response_text="an answer")
        PromptResult.objects.filter(pk=r.pk).update(checked_at=timezone.now() - timedelta(days=days_ago))
        for d in domains:
            PromptCitation.objects.create(prompt_result=r, url=f"https://{d}/a", domain=d)

    def track(self, run):
        return PromptTrack.objects.create(analysis_run=run, prompt_text="best store")

    def citations(self):
        with signed_in(OWNER):
            res = APIClient().get(f"/api/analyzer/runs/s/{self.new.slug}/citations/")
        self.assertEqual(res.status_code, 200)
        return res.data

    def counts(self, rows):
        return {r["domain"]: r["total"] for r in rows}

    def test_prompts_moved_onto_the_new_run_still_compare_with_the_old_answers(self):
        track = self.track(self.new)  # moved here by the re-analysis, with its history
        self.answer(track, "etsy.com", "gone.com", days_ago=9.5)
        self.answer(track, "etsy.com", "fresh.com", days_ago=0.5)
        data = self.citations()
        self.assertEqual(self.counts(data["domains"]), {"etsy.com": 1, "fresh.com": 1})
        self.assertEqual(data["answers"], 1)
        self.assertEqual(self.counts(data["previous"]["domains"]), {"etsy.com": 1, "gone.com": 1})
        self.assertEqual(data["previous"]["total_citations"], 2)

    def test_prompts_left_on_the_old_run_compare_with_that_run(self):
        self.answer(self.track(self.old), "etsy.com", days_ago=9.5)
        self.answer(self.track(self.new), "fresh.com", days_ago=0.5)
        self.assertEqual(self.counts(self.citations()["previous"]["domains"]), {"etsy.com": 1})

    def test_re_running_a_prompt_keeps_the_comparison(self):
        track = self.track(self.new)
        self.answer(track, "etsy.com", days_ago=9.5)
        self.answer(track, "fresh.com", days_ago=0.5)
        self.answer(track, "newer.com", days_ago=0.1)
        data = self.citations()
        self.assertEqual(self.counts(data["domains"]), {"newer.com": 1})
        self.assertEqual(self.counts(data["previous"]["domains"]), {"etsy.com": 1})

    def test_a_first_analysis_has_nothing_before_it(self):
        self.old.delete()
        self.answer(self.track(self.new), "etsy.com", days_ago=0.5)
        self.assertIsNone(self.citations()["previous"])
