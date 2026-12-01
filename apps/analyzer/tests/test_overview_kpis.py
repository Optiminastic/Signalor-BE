"""The Overview's five KPIs, computed on the server (GET runs/s/<slug>/kpis/)."""

from datetime import date, timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, Competitor, PromptCitation, PromptResult, PromptTrack
from apps.analyzer.services import overview_kpis as kpis
from apps.analyzer.tests.auth_helpers import signed_in
from apps.integrations.models import GADataSnapshot, Integration
from apps.organizations.models import Organization

OWNER = "owner@brand.in"


def make_run(org, *, mentions, citations=(), days_ago=0, competitors=()):
    """mentions: {engine: (answers that name the brand, total answers)}; citations: (domain, is_brand)."""
    run = AnalysisRun.objects.create(
        url="https://brand.in",
        email=OWNER,
        brand_name="Brand",
        organization=org,
        status=AnalysisRun.Status.COMPLETE,
    )
    AnalysisRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(days=days_ago))
    run.refresh_from_db()
    track = PromptTrack.objects.create(analysis_run=run, prompt_text="best 3d store")
    results = []
    for engine, (named, total) in mentions.items():
        for i in range(total):
            results.append(
                PromptResult.objects.create(
                    prompt_track=track,
                    engine=engine,
                    response_text="x",
                    brand_mentioned=i < named,
                    sentiment=PromptResult.Sentiment.POSITIVE
                    if i < named
                    else PromptResult.Sentiment.NEUTRAL,
                )
            )
    for domain, is_brand in citations:
        PromptCitation.objects.create(
            prompt_result=results[0], url=f"https://{domain}/", domain=domain, is_brand=is_brand
        )
    for name, url in competitors:
        Competitor.objects.create(analysis_run=run, name=name, url=url)
    return run, results


class KpiFormulaTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)

    def test_formulas_on_hand_checkable_numbers(self):
        # chatgpt: 1 of 4 answers name the brand (25%); gemini: 3 of 4 (75%) -> visibility 50%
        run, _ = make_run(
            self.org,
            mentions={"chatgpt": (1, 4), "gemini": (3, 4)},
            citations=[("brand.in", True), ("rival.in", False), ("rival.in", False), ("news.com", False)],
            competitors=[("Rival", "https://rival.in")],
        )
        out = kpis.overview_kpis(run)
        self.assertEqual(out["ai_visibility"]["value"], 50.0)
        # rival cited in 1 chatgpt answer of 4 (25%), 0 of 4 gemini -> 12.5; sov = 50 / (50 + 12.5)
        self.assertEqual(out["share_of_voice"]["value"], 80.0)
        self.assertEqual(out["citation_share"]["value"], 25)  # 1 brand citation of 4
        self.assertEqual(out["sentiment"]["value"], 100)  # every naming answer is positive
        self.assertIsNone(out["previous_run"])
        self.assertIsNone(out["ai_visibility"]["change"])

    def test_no_competitors_means_share_of_voice_is_100(self):
        run, _ = make_run(self.org, mentions={"chatgpt": (1, 4)})
        self.assertEqual(kpis.overview_kpis(run)["share_of_voice"]["value"], 100.0)

    def test_nothing_measured_is_null_not_zero(self):
        run, _ = make_run(self.org, mentions={"chatgpt": (0, 4)})
        out = kpis.overview_kpis(run)
        self.assertEqual(out["ai_visibility"]["value"], 0.0)
        self.assertIsNone(out["share_of_voice"]["value"])  # nobody named: nothing to share
        self.assertIsNone(out["citation_share"]["value"])  # no citations at all
        self.assertIsNone(out["sentiment"]["value"])  # no answer names the brand

    def test_change_is_against_the_previous_completed_analysis(self):
        make_run(self.org, mentions={"chatgpt": (1, 4)}, days_ago=7)
        run, _ = make_run(self.org, mentions={"chatgpt": (2, 4)})
        out = kpis.overview_kpis(run)
        self.assertEqual(out["ai_visibility"]["previous"], 25.0)
        self.assertEqual(out["ai_visibility"]["change"], 25.0)
        self.assertIsNotNone(out["previous_run"])


class AiTrafficTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run, _ = make_run(self.org, mentions={"chatgpt": (1, 2)})

    def test_without_google_analytics_it_asks_to_connect(self):
        self.assertEqual(kpis.ai_traffic(self.run)["state"], "connect")

    def test_counts_only_sessions_referred_by_ai_engines(self):
        ga = Integration.objects.create(organization=self.org, provider=Integration.Provider.GOOGLE_ANALYTICS)
        GADataSnapshot.objects.create(
            integration=ga,
            date_start=date(2026, 11, 1),
            date_end=date(2026, 11, 30),
            sync_status="complete",
            traffic_sources=[
                {"source": "chatgpt.com", "medium": "referral", "sessions": 12},
                {"source": "perplexity.ai", "medium": "referral", "sessions": 3},
                {"source": "google", "medium": "organic", "sessions": 400},
                {"source": "(direct)", "medium": "(none)", "sessions": 90},
            ],
        )
        out = kpis.ai_traffic(self.run)
        self.assertEqual((out["state"], out["value"]), ("ready", 15))
        self.assertEqual(out["period"], {"start": "2026-11-01", "end": "2026-11-30"})


class KpiEndpointTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run, _ = make_run(self.org, mentions={"chatgpt": (1, 4)})
        self.client = APIClient()

    def test_returns_the_five_kpis(self):
        body = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/kpis/").json()
        for key in ("ai_visibility", "share_of_voice", "citation_share", "sentiment", "ai_traffic"):
            self.assertIn(key, body)

    def test_unknown_brand_is_404(self):
        self.assertEqual(self.client.get("/api/analyzer/runs/s/nope/kpis/").status_code, 404)

    def test_a_signed_in_stranger_gets_404(self):
        with signed_in("stranger@other.com"):
            res = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/kpis/")
        self.assertEqual(res.status_code, 404)


class RoundingTests(TestCase):
    def test_half_up_like_the_dashboard(self):
        """Run 11: one engine at 10% of 8 engines = 1.25, which the dashboard shows as 1.3."""
        self.assertEqual(kpis._round(1.25), 1.3)
        self.assertEqual(kpis._round(1.24), 1.2)


class RunScoreTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)

    def test_saved_snapshot_and_replace_on_rescore(self):
        from apps.analyzer.models import RunScore
        from apps.analyzer.services.run_scoring import save_run_score

        # 1 of 4 answers names the brand (visibility 25), 1 of 2 citations is ours (50),
        # no competitors (share of voice left out), 1 mention (sentiment left out).
        run, _ = make_run(
            self.org, mentions={"chatgpt": (1, 4)}, citations=[("brand.in", True), ("x.com", False)]
        )
        score = save_run_score(run)
        self.assertEqual(score.value, 37.5)  # (0.25*25 + 0.25*50) / 0.5
        self.assertEqual(set(score.left_out), {"share_of_voice", "sentiment"})
        Competitor.objects.create(analysis_run=run, name="Rival", url="https://rival.in")
        save_run_score(run)
        self.assertEqual(RunScore.objects.filter(analysis_run=run).count(), 1)  # replaced, not duplicated
        self.assertIn("share_of_voice", RunScore.objects.get(analysis_run=run).used)

    def test_kpis_endpoint_returns_the_score_even_before_it_is_saved(self):
        run, _ = make_run(self.org, mentions={"chatgpt": (1, 4)})
        body = APIClient().get(f"/api/analyzer/runs/s/{run.slug}/kpis/").json()
        self.assertEqual(body["score"]["version"], 1)
        self.assertEqual(body["score"]["value"], 25.0)  # only visibility counts here
