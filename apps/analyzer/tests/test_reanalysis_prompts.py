"""A re-analysis asks the brand's own tracked prompts, not a fresh AI-written set.

Run: python manage.py test apps.analyzer.tests.test_reanalysis_prompts
"""

from contextlib import ExitStack
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, PromptTrack
from apps.analyzer.services.brand_prompts import MAX_CARRIED_PROMPTS, tracked_prompts
from apps.organizations.models import Organization

OWNER = "owner@gifts.example"
VIEW = "apps.analyzer.views.runs"


def make_run(org, *, days_ago=0, status="complete"):
    run = AnalysisRun.objects.create(organization=org, url=org.url, email=OWNER, status=status)
    AnalysisRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(days=days_ago))
    return run


def track(run, text, *, deleted=False):
    return PromptTrack.objects.create(
        analysis_run=run, prompt_text=text, deleted_at=timezone.now() if deleted else None
    )


class TrackedPromptsTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Gifts", url="https://gifts.example/", owner_email=OWNER)

    def test_live_prompts_of_the_newest_run_in_order(self):
        old = make_run(self.org, days_ago=3)
        track(old, "old prompt")
        new = make_run(self.org, days_ago=1)
        track(new, "best 3d gifts")
        track(new, "removed one", deleted=True)
        track(new, "my edited prompt")
        self.assertEqual(tracked_prompts(self.org), ["best 3d gifts", "my edited prompt"])

    def test_skips_a_newer_run_with_no_prompts(self):
        older = make_run(self.org, days_ago=2)
        track(older, "kept prompt")
        make_run(self.org, days_ago=0, status="failed")
        self.assertEqual(tracked_prompts(self.org), ["kept prompt"])

    def test_dedupes_and_caps(self):
        run = make_run(self.org)
        track(run, "Same")
        track(run, " same ")
        for i in range(MAX_CARRIED_PROMPTS + 5):
            track(run, f"prompt {i}")
        prompts = tracked_prompts(self.org)
        self.assertEqual(prompts[0], "Same")
        self.assertEqual(len(prompts), MAX_CARRIED_PROMPTS)

    def test_no_brand_or_no_prompts_is_empty(self):
        self.assertEqual(tracked_prompts(None), [])
        make_run(self.org)
        self.assertEqual(tracked_prompts(self.org), [])

    def test_another_brands_prompts_are_never_used(self):
        other = Organization.objects.create(
            name="Other", url="https://other.example/", owner_email="x@other.example"
        )
        track(make_run(other), "their prompt")
        self.assertEqual(tracked_prompts(self.org), [])


class StartAnalysisCarriesPromptsTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Gifts", url="https://gifts.example/", owner_email=OWNER)
        previous = make_run(self.org, days_ago=2)
        track(previous, "best 3d printed gifts india")
        track(previous, "personalised moon lamp delivery")

    def start(self, **extra):
        patches = [
            mock.patch(f"{VIEW}._gate_onboarding_endpoint", return_value=(True, "")),
            mock.patch(f"{VIEW}.analysis_allowed_for_email", return_value=(True, "")),
            mock.patch(f"{VIEW}.prompt_batch_would_exceed", return_value=(False, "")),
            mock.patch(f"{VIEW}.analysis_count_limit_reached", return_value=(False, "")),
            mock.patch("apps.analyzer.run_guard.cooldown_until", return_value=None),
            mock.patch(f"{VIEW}.start_analysis_task"),
        ]
        body = {
            "url": self.org.url,
            "email": OWNER,
            "org_id": self.org.id,
            "run_type": "single_page",
            **extra,
        }
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            res = self.client.post("/api/analyzer/analyze/", body, content_type="application/json")
        self.assertEqual(res.status_code, 201, res.content)
        return AnalysisRun.objects.get(pk=res.json()["id"])

    def test_reanalyze_asks_the_brands_tracked_prompts(self):
        run = self.start()
        self.assertEqual(
            run.onboarding_prompts, ["best 3d printed gifts india", "personalised moon lamp delivery"]
        )

    def test_onboarding_prompts_win_over_tracked_ones(self):
        run = self.start(verify_org_workspace=True, brand_name="Gifts", prompts=["a brand new prompt"])
        self.assertEqual(run.onboarding_prompts, ["a brand new prompt"])
