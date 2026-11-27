"""The "Cited" stage: an AI answer cited the exact page an action produced, after it
went live. Anything looser would credit an action with citations it didn't earn."""

from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, PromptCitation, PromptResult, PromptTrack
from apps.organizations.models import Organization
from apps.signals.ledger.citations import citations_for, page_key
from apps.signals.ledger.types import Actor, Kind, LedgerAction

OWNER = "owner@acme.com"
ARTICLE = "https://runnersdigest.co.uk/best-trail-shoes"


class PageKeyTests(TestCase):
    def test_ignores_scheme_www_trailing_slash_and_tags(self):
        self.assertEqual(
            page_key("https://www.runnersdigest.co.uk/best-trail-shoes/?utm_source=x&sg=1#a"),
            "runnersdigest.co.uk/best-trail-shoes",
        )
        self.assertEqual(page_key(""), "")


class CitationsTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.live = self.now - timedelta(days=20)
        self.org = Organization.objects.create(name="Acme", owner_email=OWNER, url="https://acme.com")
        self.run = AnalysisRun.objects.create(url="https://acme.com", organization=self.org, email=OWNER)
        self.article = self._action(1, ARTICLE)

    def _action(self, source_id, evidence_url, kind=Kind.SATELLITE_ARTICLE):
        return LedgerAction(
            source="growth_task",
            source_id=source_id,
            kind=kind,
            title="t",
            actor=Actor.SIGNALOR,
            status="done",
            at=self.live,
            live_at=self.live,
            evidence_url=evidence_url,
        )

    def _cite(self, url, engine="chatgpt", days_ago=5, prompt="best trail shoes uk", run=None, deleted=False):
        track = PromptTrack.objects.create(analysis_run=run or self.run, prompt_text=prompt)
        if deleted:
            PromptTrack.objects.filter(pk=track.pk).update(deleted_at=self.now)
        result = PromptResult.objects.create(prompt_track=track, engine=engine)
        PromptResult.objects.filter(pk=result.pk).update(checked_at=self.now - timedelta(days=days_ago))
        domain = url.split("/")[2]
        PromptCitation.objects.create(prompt_result=result, url=url, domain=domain)

    def find(self, *actions):
        return citations_for(self.org, list(actions or [self.article]), self.now - timedelta(days=90))

    def test_an_answer_citing_the_articles_page_after_it_went_live_counts(self):
        self._cite("https://www.runnersdigest.co.uk/best-trail-shoes/?utm_source=chatgpt.com")
        self._cite(ARTICLE, engine="perplexity", prompt="waterproof trail shoes", days_ago=2)
        cited = self.find()["growth_task:1"]
        self.assertEqual(cited.engines, ["Perplexity", "ChatGPT"])
        self.assertEqual(cited.detail, "Perplexity, ChatGPT · 2 prompts")
        self.assertEqual(cited.first_at.date(), (self.now - timedelta(days=5)).date())

    def test_citations_before_it_went_live_another_page_or_brand_or_deleted_prompts_dont(self):
        other_org = Organization.objects.create(name="Other", owner_email="x@o.com")
        other_run = AnalysisRun.objects.create(url="https://o.com", organization=other_org, email="x@o.com")
        self._cite(ARTICLE, days_ago=30)  # before live
        self._cite("https://runnersdigest.co.uk/another-post")  # another page on the same site
        self._cite(ARTICLE, run=other_run)  # another brand's prompt
        self._cite(ARTICLE, deleted=True)  # a deleted prompt
        self.assertEqual(self.find(), {})

    def test_fixes_without_their_own_page_are_never_credited(self):
        self._cite("https://acme.com/")
        fix = self._action(2, "https://github.com/acme/site/pull/4", kind=Kind.SCHEMA_FIX)
        self.assertEqual(self.find(fix), {})


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class CitedStageInTheApiTests(CitationsTests):
    def test_the_api_fills_the_cited_stage_and_lists_the_prompts(self):
        from apps.growth_agent.models import GrowthCycle, GrowthProgram, GrowthTask

        program = GrowthProgram.objects.create(organization=self.org, created_by_email=OWNER)
        cycle = GrowthCycle.objects.create(
            program=program, starts_on=self.now.date(), ends_on=self.now.date()
        )
        task = GrowthTask.objects.create(
            cycle=cycle,
            week=1,
            scheduled_for=self.now.date(),
            channel="satellite_content",
            tactic="t",
            title="Trail shoes",
            status="done",
            evidence_url=ARTICLE,
            verified_at=self.live,
        )
        self._cite(ARTICLE)
        with mock.patch("core.auth.identity.verified_email", return_value=OWNER):
            body = self.client.get(f"/api/signals/runs/s/{self.run.slug}/actions/").json()
        [action] = body["actions"]
        self.assertEqual(action["id"], f"growth_task:{task.id}")
        cited = next(s for s in action["stages"] if s["key"] == "cited")
        self.assertEqual(cited["detail"], "ChatGPT · 1 prompt")
        self.assertEqual(action["citations"][0]["prompt"], "best trail shoes uk")
        self.assertTrue(body["sources"]["citations"])
