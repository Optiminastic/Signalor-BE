"""AI usage by day: real tokens only, the caller's own, in words an owner understands."""

import json
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.ai_usage import ai_usage_by_day
from apps.admin_console.models import AIUsageEvent
from apps.analyzer.tests.auth_helpers import as_verified
from core.llm import usage

OWNER = "owner@acme-brand.com"
OTHER = "other@else-brand.com"


def _call(email=OWNER, *, purpose="growth-chat", feature="growth", tokens=(900, 100), days_ago=0):
    return AIUsageEvent.objects.create(
        created_at=timezone.now() - timedelta(days=days_ago),
        email=email,
        feature=feature,
        purpose=purpose,
        prompt_tokens=tokens[0],
        completion_tokens=tokens[1],
        cost_usd=0.1234,
        model="openai/gpt-x",
    )


class AIUsageByDayTests(TestCase):
    def test_calls_of_one_job_add_up_per_day(self):
        _call()
        _call(tokens=(100, 50))
        _call(days_ago=2)
        jobs = ai_usage_by_day(OWNER)["jobs"]
        self.assertEqual(len(jobs), 2)
        today = jobs[-1]
        self.assertEqual(
            (today["label"], today["group"], today["times"], today["tokens_in"], today["tokens_out"]),
            ("Chat replies", "agent", 2, 1000, 150),
        )

    def test_a_retry_joins_its_job_and_a_failed_try_is_not_counted(self):
        _call(purpose="Generate Brand Prompts", feature="other")
        _call(purpose="Generate Brand Prompts (repair) (retry)", feature="other")
        _call(purpose="Generate Brand Prompts (retry)", feature="other", tokens=(0, 0))
        (job,) = ai_usage_by_day(OWNER)["jobs"]
        self.assertEqual((job["label"], job["times"], job["tokens_in"]), ("Prompt ideas", 2, 1800))

    def test_work_the_agent_started_stays_the_agents(self):
        _call(purpose="content-article-revise", feature="growth")
        _call(purpose="content-article-revise", feature="other")
        groups = {(j["group"], j["label"]) for j in ai_usage_by_day(OWNER)["jobs"]}
        self.assertEqual(groups, {("agent", "Articles"), ("content", "Articles")})

    def test_an_unknown_job_follows_its_feature(self):
        _call(purpose="brand-new-thing", feature="blog")
        _call(purpose="brand-new-thing", feature="other")
        labels = {j["label"] for j in ai_usage_by_day(OWNER)["jobs"]}
        self.assertEqual(labels, {"Other content work", "Other AI work"})

    def test_only_the_window_counts(self):
        _call(days_ago=40)
        detail = ai_usage_by_day(OWNER)
        self.assertEqual(detail["jobs"], [])
        self.assertIsNone(detail["counted_since"])

    def test_says_when_counting_began_inside_the_window(self):
        first = _call(OTHER, days_ago=5)
        self.assertEqual(ai_usage_by_day(OWNER)["counted_since"], first.created_at.date().isoformat())

    def test_an_account_sees_its_own_usage_and_never_the_cost_or_model(self):
        _call()
        _call(OTHER, purpose="blog", feature="blog")
        with as_verified(OWNER):
            r = self.client.get(reverse("accounts:usage-ai"), {"email": OTHER})
        self.assertEqual(r.status_code, 200)
        body = json.dumps(r.json())
        self.assertEqual([j["label"] for j in r.json()["jobs"]], ["Chat replies"])
        for hidden in ("0.1234", "cost", "gpt-x", "growth-chat"):
            self.assertNotIn(hidden, body)


class BackgroundJobsAreCountedTests(TestCase):
    """A background job has no signed-in user, so it must name the brand's owner itself."""

    def test_agent_task_and_draft_calls_belong_to_the_owner(self):
        from apps.analyzer.models import ContentDraft
        from apps.analyzer.services import content_drafts
        from apps.growth_agent import analysis_tasks
        from apps.growth_agent.models import GrowthProgram
        from apps.organizations.models import Organization

        org = Organization.objects.create(name="Acme", owner_email=OWNER, url="https://acme-brand.com")
        program = GrowthProgram.objects.create(organization=org)
        draft = ContentDraft.objects.create(organization=org)
        seen = []

        def note(*_args):
            seen.append(usage.current())

        with (
            mock.patch("apps.growth_agent.services.site_watch.watch.run_check", note),
            mock.patch("django.db.close_old_connections"),
            mock.patch.object(content_drafts, "close_old_connections"),
            mock.patch.object(content_drafts, "generate_draft", note),
        ):
            analysis_tasks._check_site(program.pk)
            content_drafts._run(draft.pk)
        self.assertEqual([(a.email, a.feature) for a in seen], [(OWNER, "growth"), (OWNER, "fixes")])
        self.assertIsNone(usage.current())

    def test_a_job_whose_row_is_gone_still_runs(self):
        from apps.growth_agent import analysis_tasks

        with analysis_tasks._metered("GrowthTask", 999999, "cycle__program__organization__owner_email"):
            self.assertEqual(usage.current().email, "")
