"""Site Audit as the analysis engine: results saved, issues become actions, endpoint, switch."""

from unittest import mock

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.analyzer.action_sync import materialize_run_actions
from apps.analyzer.models import (
    AnalysisRun,
    Competitor,
    PromptCitation,
    PromptResult,
    PromptTrack,
    Recommendation,
    RunScore,
    UserAction,
)
from apps.analyzer.services.score_engine import ScoreInputs, compute_score
from apps.analyzer.site_audit import runner
from apps.analyzer.site_audit.client import SiteAuditError
from apps.analyzer.tests.test_site_audit_mapping import JOB, PROMPTS_RESULT
from apps.organizations.models import Organization

OWNER = "owner@acme.com"
KPIS = {
    "ai_visibility": 25.0,
    "share_of_voice": 40.0,
    "citation_share": 10.0,
    "sentiment": None,
    "naming_answers": 5,
}
SNAP = {
    **JOB,
    "prompts": {"status": "done", "result": {"costs": {"total_usd": 0.25}, **PROMPTS_RESULT}},
    "overview": {**JOB["overview"], "brand": "Acme", "kpis": KPIS},
}


class FakeClient:
    def __init__(self, snap=SNAP, fail=None):
        self.snap, self.fail = snap, fail

    def start(self, url, **kw):
        self.started_with = kw
        if self.fail:
            raise self.fail
        return "job1"

    def wait(self, job_id, on_progress=None, *, max_pages=100):
        if on_progress:
            on_progress({**self.snap, "finished": False, "percent": 50, "lighthouse": {"status": "running"}})
        return self.snap


class RunnerTests(TestCase):
    def setUp(self):
        # No real model call; each test sets the tone it needs.
        patcher = mock.patch("apps.analyzer.pipeline.answer_sentiment.classify", return_value="neutral")
        self.classify = patcher.start()
        self.addCleanup(patcher.stop)
        rivals = mock.patch("apps.analyzer.site_audit.rivals.ask_structured", return_value=None)
        rivals.start()  # None: every named brand is kept
        self.addCleanup(rivals.stop)
        self.org = Organization.objects.create(name="Acme", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(organization=self.org, url="https://acme.com", email=OWNER)

    def _run(self, client):
        with mock.patch.object(runner.SiteAuditClient, "from_settings", return_value=client):
            runner.run_site_audit_analysis(self.run.id)
        self.run.refresh_from_db()

    def test_saves_score_overview_competitors_and_recommendations(self):
        self._run(FakeClient())
        self.assertEqual(self.run.status, AnalysisRun.Status.COMPLETE)
        self.assertEqual(self.run.progress, 100)
        # The Signalor score from main's score engine, fed the Site Audit's KPIs.
        expected = compute_score(
            ScoreInputs(
                ai_visibility=25.0,
                share_of_voice=40.0,
                citation_share=10.0,
                sentiment=50.0,
                naming_answers=5,
                competitors=2,
            )
        )
        self.assertEqual(self.run.score.value, expected["value"])
        self.assertIsNotNone(self.run.actions_ready_at)
        self.assertEqual(self.run.brand_name, "Acme")
        self.assertEqual(self.run.llm_cost_usd, 0.25)
        self.assertEqual(self.run.site_audit["signalor"]["score"], 61)
        self.assertEqual(
            list(self.run.competitors.values_list("name", flat=True)), ["Otterly.AI", "Profound"]
        )
        self.assertEqual(self.run.recommendations.count(), 5)

    def test_prompts_answers_and_citations_fill_the_prompt_tracker_tables(self):
        PromptTrack.objects.create(analysis_run=self.run, prompt_text="my own prompt", is_custom=True)
        self._run(FakeClient())
        self._run(FakeClient())  # a retry must not duplicate prompts
        tracks = PromptTrack.objects.filter(analysis_run=self.run, is_custom=False)
        self.assertEqual(list(tracks.values_list("prompt_text", flat=True)), ["best hosting for next.js"])
        self.assertTrue(PromptTrack.objects.filter(analysis_run=self.run, is_custom=True).exists())
        results = {r.engine: r for r in PromptResult.objects.filter(prompt_track__in=tracks)}
        self.assertEqual(sorted(results), ["chatgpt", "claude"])  # no Google search rows
        self.assertTrue(results["chatgpt"].brand_mentioned)
        self.assertEqual(results["chatgpt"].rank_position, 2)
        self.assertFalse(results["claude"].brand_mentioned)
        cites = PromptCitation.objects.filter(prompt_result=results["chatgpt"]).order_by("position")
        self.assertEqual([(c.domain, c.is_brand) for c in cites], [("acme.com", True), ("dev.to", False)])

    def test_the_tone_of_answers_naming_the_brand_is_saved_and_scored(self):
        self.classify.return_value = "positive"
        self._run(FakeClient())
        self.assertEqual(self.classify.call_count, 1)  # only the answer that names the brand
        self.assertEqual(self.classify.call_args.args[:2], ("Vercel and Netlify...", "Acme"))
        tones = dict(
            PromptResult.objects.filter(prompt_track__analysis_run=self.run).values_list(
                "engine", "sentiment"
            )
        )
        self.assertEqual(tones, {"chatgpt": "positive", "claude": "neutral"})
        self.assertEqual(self.run.site_audit["kpis"]["sentiment"], 100.0)
        self.assertIn("sentiment", self.run.score.used)

    def test_a_failed_tone_check_does_not_fail_the_analysis(self):
        self.classify.side_effect = RuntimeError("model down")
        self._run(FakeClient())
        self.assertEqual(self.run.status, AnalysisRun.Status.COMPLETE)

    def test_a_re_analysis_reads_the_tone_again(self):
        self._run(FakeClient())
        self.classify.return_value = "negative"
        self._run(FakeClient())
        self.assertEqual(self.run.site_audit["kpis"]["sentiment"], -100.0)

    def test_codoseo_crawl_is_stored_and_served_apart_from_the_overview(self):
        self._run(FakeClient())
        self.assertEqual(len(self.run.site_audit["details"]["codoseo"]["pages"]), 2)
        client = APIClient()
        overview = client.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/").data["overview"]
        self.assertNotIn("details", overview)
        crawl = client.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/codoseo/").data["codoseo"]
        self.assertEqual(crawl["checks"]["h1_missing"]["severity"], "warning")
        self.assertEqual(client.get("/api/analyzer/runs/s/nope123/site-audit/codoseo/").status_code, 404)
        geo = client.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/geo/").data
        self.assertIn("geo", geo)  # the fixture's GEO report has no score parts, but the key is served
        self.assertEqual(
            client.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/llm_logs/").status_code, 404
        )

    def test_issues_become_actions_through_action_sync(self):
        self._run(FakeClient())
        created, _total = materialize_run_actions(self.run, OWNER)
        self.assertEqual(created, 5)
        self.assertTrue(
            UserAction.objects.filter(
                user_email=OWNER, title='Some pages show a "page not found" error'
            ).exists()
        )

    def test_a_retry_replaces_rather_than_duplicates(self):
        self._run(FakeClient())
        self._run(FakeClient())
        self.assertEqual(Recommendation.objects.filter(analysis_run=self.run).count(), 5)
        self.assertEqual(Competitor.objects.filter(analysis_run=self.run).count(), 2)

    def test_service_failure_marks_the_run_failed_with_the_reason(self):
        self._run(FakeClient(fail=SiteAuditError("Site Audit stayed busy")))
        self.assertEqual(self.run.status, AnalysisRun.Status.FAILED)
        self.assertIn("Site Audit stayed busy", self.run.error_message)
        self.assertEqual(self.run.recommendations.count(), 0)

    def test_onboarding_prompts_are_sent_to_the_audit_to_ask(self):
        self.run.onboarding_prompts = ["  best 3D printing store in India ", "", "cheap PLA filament"]
        self.run.save(update_fields=["onboarding_prompts"])
        client = FakeClient()
        self._run(client)
        self.assertEqual(
            client.started_with["custom_prompts"], ["best 3D printing store in India", "cheap PLA filament"]
        )

    def test_without_onboarding_prompts_the_audit_writes_its_own(self):
        client = FakeClient()
        self._run(client)
        self.assertEqual(client.started_with["custom_prompts"], [])

    def test_first_analysis_names_no_previous_job(self):
        client = FakeClient(snap={**SNAP, "id": "aaaaaaaaaa"})
        self._run(client)
        self.assertEqual(client.started_with["previous_job"], "")
        self.assertEqual(self.run.site_audit["details"]["job_id"], "aaaaaaaaaa")

    def test_later_analysis_compares_with_this_brands_previous_job_only(self):
        self._run(FakeClient(snap={**SNAP, "id": "aaaaaaaaaa"}))
        other_org = Organization.objects.create(name="Other", owner_email="x@other.com")
        AnalysisRun.objects.create(  # another account's newer run of a site: never used
            organization=other_org,
            url="https://acme.com",
            email="x@other.com",
            status=AnalysisRun.Status.COMPLETE,
            site_audit={"details": {"job_id": "ffffffffff"}},
        )
        nxt = AnalysisRun.objects.create(organization=self.org, url="https://acme.com", email=OWNER)
        client = FakeClient(snap={**SNAP, "id": "bbbbbbbbbb"})
        with mock.patch.object(runner.SiteAuditClient, "from_settings", return_value=client):
            runner.run_site_audit_analysis(nxt.pk)
        self.assertEqual(client.started_with["previous_job"], "aaaaaaaaaa")

    @override_settings(SIGNALOR_ANALYSIS_ENGINE="site_audit")
    def test_engine_switch_routes_the_analysis_to_the_site_audit(self):
        from apps.analyzer.tasks.analysis import run_single_page_analysis

        with mock.patch("apps.analyzer.site_audit.runner.run_site_audit_analysis") as sa:
            run_single_page_analysis(self.run.id)
        sa.assert_called_once_with(self.run.id)


@override_settings(AI_USAGE_TRACKING=True, AI_USAGE_SYNC=True)
class AIUsageTests(TestCase):
    """The audit service asks the engines itself; its tokens still count for the owner."""

    STEPS = {
        "Engine answer": {"requests": 50, "usd": 0.5, "tokens_in": 4000, "tokens_out": 9000},
        "Write prompts + fan-out": {"requests": 1, "usd": 0.01, "tokens_in": 300, "tokens_out": 200},
        "Google search": {"requests": 10, "usd": 0.01, "tokens_in": 0, "tokens_out": 0},
    }

    def test_tokens_are_counted_once_per_analysis(self):
        from apps.accounts.ai_usage import ai_usage_by_day

        org = Organization.objects.create(name="Acme", owner_email=OWNER, url="https://acme.com")
        run = AnalysisRun.objects.create(organization=org, url="https://acme.com", email=OWNER)
        result = {**SNAP["prompts"]["result"], "costs": {"total_usd": 0.52, "by_step": self.STEPS}}
        snap = {**SNAP, "prompts": {"status": "done", "result": result}}
        with mock.patch("apps.analyzer.pipeline.answer_sentiment.classify", return_value="neutral"):
            runner.save_results(run, snap)
            runner.save_results(run, snap)
        jobs = ai_usage_by_day(OWNER)["jobs"]
        self.assertEqual(
            [(j["label"], j["group"], j["tokens_in"], j["tokens_out"]) for j in jobs],
            [("AI answers collected", "analysis", 4000, 9000), ("Prompt ideas", "other", 300, 200)],
        )


class OverviewEndpointTests(TestCase):
    def setUp(self):
        org = Organization.objects.create(name="Acme", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            organization=org,
            url="https://acme.com",
            email=OWNER,
            status=AnalysisRun.Status.COMPLETE,
            progress=100,
            site_audit={"signalor": {"score": 61}},
        )
        RunScore.objects.create(analysis_run=self.run, value=61, version=1)
        self.client = APIClient()

    def test_returns_the_stored_overview_and_progress(self):
        res = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["overview"], {"signalor": {"score": 61}})
        self.assertEqual((res.data["status"], res.data["progress"], res.data["score"]), ("complete", 100, 61))
        self.assertNotIn("llm_logs", res.data)

    def test_unknown_slug_is_404(self):
        self.assertEqual(self.client.get("/api/analyzer/runs/s/nope123/site-audit/").status_code, 404)

    def test_legacy_runs_have_no_overview(self):
        self.run.site_audit = None
        self.run.save()
        res = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/")
        self.assertIsNone(res.data["overview"])
