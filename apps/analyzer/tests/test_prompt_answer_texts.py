"""Full answer texts for one prompt (GET runs/s/<slug>/prompts/<id>/texts/)."""

from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, PromptResult, PromptTrack
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

OWNER = "owner@brand.in"


class PromptAnswerTextsTests(TestCase):
    def setUp(self):
        cache.clear()
        org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://brand.in", email=OWNER, brand_name="Brand", organization=org, status="complete"
        )
        self.track = PromptTrack.objects.create(analysis_run=self.run, prompt_text="best broker")

    def answer(self, text, days_ago=0, engine="chatgpt", track=None):
        r = PromptResult.all_objects.create(
            prompt_track=track or self.track, engine=engine, response_text=text
        )
        PromptResult.all_objects.filter(pk=r.pk).update(checked_at=timezone.now() - timedelta(days=days_ago))
        return r

    def get(self, query="", email=OWNER, track=None):
        url = f"/api/analyzer/runs/s/{self.run.slug}/prompts/{(track or self.track).pk}/texts/{query}"
        with signed_in(email):
            return APIClient().get(url)

    def test_returns_full_text_newest_first(self):
        old = self.answer("old " * 300, days_ago=5)
        new = self.answer("new answer", days_ago=1)
        res = self.get()
        self.assertEqual(res.status_code, 200)
        self.assertEqual([r["id"] for r in res.data["results"]], [new.pk, old.pk])
        self.assertEqual(len(res.data["results"][1]["response_text"]), len("old " * 300))

    def test_since_leaves_out_older_answers(self):
        self.answer("old", days_ago=40)
        recent = self.answer("recent", days_ago=2)
        since = (timezone.now() - timedelta(days=28)).date().isoformat()
        res = self.get(f"?since={since}")
        self.assertEqual([r["id"] for r in res.data["results"]], [recent.pk])

    def test_bad_since_is_refused(self):
        self.assertEqual(self.get("?since=yesterday").status_code, 400)

    def test_search_rows_and_other_prompts_are_left_out(self):
        self.answer("google row", engine="google")
        other = PromptTrack.objects.create(analysis_run=self.run, prompt_text="other")
        self.answer("other prompt", track=other)
        mine = self.answer("mine")
        self.assertEqual([r["id"] for r in self.get().data["results"]], [mine.pk])

    def test_another_brands_owner_gets_not_found(self):
        self.answer("secret")
        self.assertEqual(self.get(email="someone@else.in").status_code, 404)

    def test_deleted_prompt_is_not_found(self):
        PromptTrack.objects.filter(pk=self.track.pk).update(deleted_at=timezone.now())
        self.assertEqual(self.get().status_code, 404)
