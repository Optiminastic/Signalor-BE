"""Overview KPIs from the live prompt-tracking data (GET runs/s/<slug>/kpis/)."""

from datetime import date, timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, Competitor, PromptCitation, PromptResult, PromptTrack, RunScore
from apps.analyzer.services import prompt_kpis as pk
from apps.analyzer.services.overview_kpis import ai_traffic
from apps.analyzer.services.run_scoring import save_run_score
from apps.analyzer.tests.auth_helpers import signed_in
from apps.integrations.models import GADataSnapshot, Integration
from apps.organizations.models import Organization

OWNER = "owner@brand.in"


class KpiCase(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://brand.in", email=OWNER, brand_name="Brand", organization=self.org, status="complete"
        )
        self.track = PromptTrack.objects.create(analysis_run=self.run, prompt_text="best 3d store")

    def answer(
        self, engine="chatgpt", text="x", named=False, sentiment="neutral", days_ago=1, cites=(), track=None
    ):
        """One stored answer, to its own prompt unless a prompt is given."""
        track = track or PromptTrack.objects.create(analysis_run=self.run, prompt_text="best 3d store")
        r = PromptResult.objects.create(
            prompt_track=track,
            engine=engine,
            response_text=text,
            brand_mentioned=named,
            sentiment=sentiment,
        )
        PromptResult.objects.filter(pk=r.pk).update(checked_at=timezone.now() - timedelta(days=days_ago))
        for domain, is_brand in cites:
            PromptCitation.objects.create(
                prompt_result=r, url=f"https://{domain}/", domain=domain, is_brand=is_brand
            )
        return r

    def kpis(self, days=30, engines=None):
        return pk.prompt_kpis(self.run, pk.window_for_days(days), engines)


class FormulaTests(KpiCase):
    def test_each_formula_on_hand_checkable_numbers(self):
        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://rival.in")
        # 4 answers: 1 names the brand (positive), 2 name Rival, 1 names nobody.
        self.answer(
            text="Brand is great",
            named=True,
            sentiment="positive",
            cites=[("brand.in", True), ("x.com", False)],
        )
        self.answer(text="Try Rival", cites=[("rival.in", False)])
        self.answer(text="Rival is fine", cites=[("y.com", False)])
        self.answer(text="no names here")
        k = self.kpis()
        self.assertEqual(k["ai_visibility"]["value"], 25.0)  # 1 of 4 answers
        self.assertEqual(k["share_of_voice"]["value"], 33.3)  # 1 / (1 brand + 2 rival)
        self.assertEqual(k["competitive_share_of_voice"]["value"], 33.3)  # 1 / (1 brand + 2 rival)
        self.assertEqual(k["citation_share"]["value"], 25.0)  # 1 cited source on our site / 4 cited sources
        self.assertEqual(k["sentiment"]["value"], 100.0)  # the one naming answer is positive

    def test_a_prompt_run_again_counts_its_latest_answer_per_engine(self):
        self.answer(text="Brand", named=True, days_ago=5, track=self.track)
        self.answer(text="nobody", days_ago=1, track=self.track)
        self.answer(engine="claude", text="Brand", named=True, days_ago=5, track=self.track)
        self.answer(engine="claude", text="", days_ago=1, track=self.track)  # no answer: keeps the older one
        k = self.kpis()
        self.assertEqual((k["answers"]["current"], k["answers"]["naming"]), (2, 1))
        self.assertEqual(k["ai_visibility"]["value"], 50.0)

    def test_only_the_four_tracked_engines_count(self):
        self.answer(text="Brand", named=True)
        for engine in ("llama", "grok", "deepseek", "google", "bing"):
            self.answer(engine=engine, text="nobody")
        k = self.kpis()
        self.assertEqual((k["answers"]["current"], k["ai_visibility"]["value"]), (1, 100.0))

    def test_answer_counts_for_the_visibility_card(self):
        self.answer(text="Brand", named=True, cites=[("brand.in", True), ("brand.in", True)])
        self.answer(text="Brand again", named=True, cites=[("x.com", False)])
        self.answer(text="nobody", cites=[("brand.in", True)])  # cites us but doesn't name us
        a = self.kpis()["answers"]
        self.assertEqual((a["current"], a["naming"], a["naming_cited"]), (3, 2, 1))

    def test_nothing_measured_is_null_not_zero(self):
        k = self.kpis()
        for name in ("ai_visibility", "share_of_voice", "citation_share", "sentiment"):
            self.assertIsNone(k[name]["value"], name)

    def test_answers_that_never_name_the_brand_score_a_neutral_zero(self):
        # Answers were measured but none names the brand: sentiment is a real 0, not a gap.
        self.answer(text="no names")
        self.answer(text="still none", engine="gemini")
        self.assertEqual(self.kpis()["sentiment"]["value"], 0.0)

    def test_the_zero_does_not_reach_the_score(self):
        self.answer(text="no names")
        score = save_run_score(self.run)
        self.assertIn("sentiment", score.left_out)

    def test_share_of_voice_is_the_brand_among_all_brand_mentions(self):
        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://rival.in")
        self.answer(text="Brand and Rival", named=True)
        self.answer(text="Rival only")
        k = self.kpis()
        # Visibility is 1 of 2 answers. Share of voice is the brand's 1 mention among
        # 3 (1 brand + 2 rival), the same number the Overview leaderboard shows.
        self.assertEqual(k["ai_visibility"]["value"], 50.0)
        self.assertEqual(k["share_of_voice"]["value"], 33.3)
        self.assertEqual(k["share_of_voice"]["value"], k["competitive_share_of_voice"]["value"])

    def test_no_brand_and_no_rival_mentions_leaves_competitive_share_null(self):
        self.answer(text="no names")
        self.assertIsNone(self.kpis()["competitive_share_of_voice"]["value"])
        # Nobody is named, but answers were measured: the card shows a real zero.
        self.assertEqual(self.kpis()["share_of_voice"]["value"], 0.0)
        self.assertEqual(self.kpis()["ai_visibility"]["value"], 0.0)  # measured: a real zero


class FilterTests(KpiCase):
    def test_date_range_only_counts_answers_inside_it(self):
        self.answer(named=True, days_ago=2)
        self.answer(named=False, days_ago=10)
        self.assertEqual(self.kpis(days=7)["ai_visibility"]["value"], 100.0)
        self.assertEqual(self.kpis(days=30)["ai_visibility"]["value"], 50.0)

    def test_engine_filter(self):
        self.answer(engine="chatgpt", named=True)
        self.answer(engine="gemini", named=False)
        self.assertEqual(self.kpis(engines=["chatgpt"])["ai_visibility"]["value"], 100.0)
        self.assertEqual(self.kpis(engines=["gemini"])["ai_visibility"]["value"], 0.0)

    def test_change_compares_the_same_prompts_over_the_previous_equal_period(self):
        self.answer(named=True, days_ago=3)  # this 7 days: 1 of 1
        self.answer(named=True, days_ago=10)  # previous 7 days: 1 of 2
        self.answer(named=False, days_ago=12)
        self.answer(named=True, days_ago=20)  # outside both periods
        v = self.kpis(days=7)["ai_visibility"]
        self.assertEqual((v["value"], v["previous"], v["change"]), (100.0, 50.0, 50.0))

    def test_no_earlier_data_hides_the_change(self):
        self.answer(named=True, days_ago=1)
        v = self.kpis(days=7)["ai_visibility"]
        self.assertIsNone(v["previous"])
        self.assertIsNone(v["change"])

    def test_deleted_prompts_are_not_counted(self):
        self.answer(named=True, track=self.track)
        PromptTrack.objects.filter(pk=self.track.pk).update(deleted_at=timezone.now())
        self.assertIsNone(self.kpis()["ai_visibility"]["value"])


class AiTrafficTests(KpiCase):
    def test_without_google_analytics_it_asks_to_connect(self):
        self.assertEqual(ai_traffic(self.run)["state"], "connect")

    def test_counts_only_the_listed_ai_referrers(self):
        ga = Integration.objects.create(organization=self.org, provider=Integration.Provider.GOOGLE_ANALYTICS)
        GADataSnapshot.objects.create(
            integration=ga, date_start=date(2026, 11, 1), date_end=date(2026, 11, 30), sync_status="complete",
            traffic_sources=[
                {"source": "chatgpt.com", "sessions": 12},
                {"source": "perplexity.ai", "sessions": 3},
                {"source": "gemini.google.com", "sessions": 2},
                {"source": "claude.ai", "sessions": 1},
                {"source": "copilot.microsoft.com", "sessions": 1},
                {"source": "google", "sessions": 400},
                {"source": "grok.com", "sessions": 9},  # not in the spec's list
            ],
        )  # fmt: skip
        self.assertEqual(ai_traffic(self.run)["value"], 19)


class EndpointTests(KpiCase):
    def get(self, query=""):
        return APIClient().get(f"/api/analyzer/runs/s/{self.run.slug}/kpis/{query}")

    def test_returns_the_kpis_the_filters_and_the_score(self):
        self.answer(named=True)
        body = self.get("?days=7&engines=chatgpt").json()
        for key in (
            "ai_visibility",
            "share_of_voice",
            "citation_share",
            "sentiment",
            "ai_traffic",
            "score",
            "period",
        ):
            self.assertIn(key, body)
        self.assertEqual(body["engines"], ["chatgpt"])

    def test_bad_filters_are_rejected(self):
        self.assertEqual(self.get("?days=0").status_code, 400)
        self.assertEqual(self.get("?days=abc").status_code, 400)
        self.assertEqual(self.get("?engines=chatgpt,altavista").status_code, 400)

    def test_unknown_brand_is_404_and_a_signed_in_stranger_too(self):
        self.assertEqual(APIClient().get("/api/analyzer/runs/s/nope/kpis/").status_code, 404)
        with signed_in("stranger@other.com"):
            self.assertEqual(self.get().status_code, 404)


class ScoreUsesTheSameKpisTests(KpiCase):
    def test_saved_score_comes_from_the_kpis(self):
        # visibility 25 (1 of 4), citation share 50 (1 citing us / 2 sources); no competitors, 1 mention
        self.answer(named=True, cites=[("brand.in", True), ("x.com", False)])
        for _ in range(3):
            self.answer()
        score = save_run_score(self.run)
        self.assertEqual(score.value, 37.5)  # (0.25*25 + 0.25*50) / 0.5
        self.assertEqual(set(score.left_out), {"share_of_voice", "sentiment"})
        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://rival.in")
        save_run_score(self.run)
        self.assertEqual(
            RunScore.objects.filter(analysis_run=self.run).count(), 1
        )  # replaced, not duplicated


class OneNumberTests(KpiCase):
    """Every tab reads one visibility (pre-launch audit #04 / #06)."""

    def test_google_search_rows_are_not_ai_answers(self):
        self.answer(engine="chatgpt", text="Brand", named=True)
        self.answer(engine="claude", text="nobody")
        self.answer(engine="google", text="serp", named=True)
        self.assertEqual(self.kpis()["ai_visibility"]["value"], 50.0)  # 1 of 2 AI answers

    def test_an_engine_that_returned_nothing_is_not_a_miss(self):
        self.answer(text="Brand", named=True)
        self.answer(text="")  # outage / timeout
        self.assertEqual(self.kpis()["ai_visibility"]["value"], 100.0)

    def test_citation_share_counts_sources_on_both_sides(self):
        self.answer(
            text="Brand", named=True, cites=[("brand.in", True), ("brand.in", True), ("x.com", False)]
        )
        self.answer(text="other", cites=[("y.com", False)])
        self.assertEqual(self.kpis()["citation_share"]["value"], 50.0)  # 2 brand sources of 4

    def test_leaderboard_uses_the_same_answers_and_matches_the_kpi(self):
        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://rival.in")
        self.answer(text="Brand is great", named=True)
        self.answer(text="Rival is fine")
        self.answer(text="Rival again")
        self.answer(text="nobody")
        k = self.kpis()
        board = {row["name"]: row for row in k["leaderboard"]}
        self.assertEqual(board["Brand"]["visibility"], k["ai_visibility"]["value"])
        self.assertTrue(board["Brand"]["is_you"])
        self.assertEqual(board["Rival"]["visibility"], 50.0)
        self.assertEqual(k["leaderboard"][0]["name"], "Rival")  # highest first

    def test_each_row_carries_the_counts_behind_its_visibility(self):
        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://rival.in")
        self.answer(text="Brand is great", named=True)
        self.answer(text="Rival is fine")
        self.answer(text="Rival again")
        self.answer(text="nobody")
        board = {row["name"]: row for row in self.kpis()["leaderboard"]}
        # Visibility is named answers over all tracked answers, so anyone can check it.
        self.assertEqual((board["Brand"]["naming"], board["Brand"]["answers"]), (1, 4))
        self.assertEqual((board["Rival"]["naming"], board["Rival"]["answers"]), (2, 4))
        for row in board.values():
            self.assertEqual(row["visibility"], round(row["naming"] / row["answers"] * 100, 1))

    def test_ranking_follows_visibility_and_not_share_of_voice(self):
        Competitor.objects.create(analysis_run=self.run, name="Alpha", url="https://alpha.in")
        Competitor.objects.create(analysis_run=self.run, name="Beta", url="https://beta.in")
        self.answer(text="Alpha and Beta")
        self.answer(text="Alpha and Beta")
        self.answer(text="Beta")
        self.answer(text="nobody")
        names = [row["name"] for row in self.kpis()["leaderboard"]]
        self.assertEqual(names, ["Beta", "Alpha", "Brand"])

    def test_a_tie_has_no_favourite_and_is_ordered_by_name(self):
        Competitor.objects.create(analysis_run=self.run, name="Zeta", url="https://zeta.in")
        Competitor.objects.create(analysis_run=self.run, name="Alpha", url="https://alpha.in")
        self.answer(text="Brand Zeta Alpha", named=True)
        self.answer(text="nobody")
        rows = self.kpis()["leaderboard"]
        # all three are named in 1 of 2 answers: your brand is not placed first for being you
        self.assertEqual({r["naming"] for r in rows}, {1})
        self.assertEqual([r["name"] for r in rows], ["Alpha", "Brand", "Zeta"])

    def test_no_answers_gives_a_board_with_zero_counts(self):
        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://rival.in")
        rows = self.kpis()["leaderboard"]
        self.assertEqual([(r["naming"], r["answers"]) for r in rows], [(0, 0), (0, 0)])

    def test_deleted_prompts_do_not_count(self):
        gone = PromptTrack.objects.create(analysis_run=self.run, prompt_text="old", deleted_at=timezone.now())
        r = PromptResult.objects.create(
            prompt_track=gone, engine="chatgpt", response_text="Brand", brand_mentioned=True
        )
        PromptResult.objects.filter(pk=r.pk).update(checked_at=timezone.now() - timedelta(days=1))
        self.answer(text="nobody")
        self.assertEqual(self.kpis()["ai_visibility"]["value"], 0.0)


class BrandIsNotItsOwnRivalTests(KpiCase):
    def test_a_competitor_on_the_brands_site_is_not_scored_or_listed(self):
        Competitor.objects.create(analysis_run=self.run, name="Brand Store", url="https://www.brand.in")
        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://rival.in")
        self.answer(text="Brand and Rival", named=True)
        names = [row["name"] for row in self.kpis()["leaderboard"]]
        self.assertEqual(sorted(names), ["Brand", "Rival"])
        listed = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/competitors/").json()
        self.assertEqual([c["name"] for c in listed], ["Rival"])


class PromptRowTests(KpiCase):
    def test_a_prompt_row_counts_the_same_answers_as_the_overview(self):
        """The rows add up to the Overview's count: latest answer per engine, empty ones left out."""
        from apps.analyzer.serializers import PromptTrackSerializer

        self.answer(text="Brand", named=True, days_ago=5, track=self.track)
        self.answer(text="nobody", days_ago=1, track=self.track)
        self.answer(engine="claude", text="Brand", named=True, track=self.track)
        self.answer(engine="gemini", text="", track=self.track)
        row = PromptTrackSerializer(self.track).data
        overview = self.kpis()["answers"]
        self.assertEqual((row["mentions"], row["total_runs"]), (1, 2))
        self.assertEqual((overview["naming"], overview["current"]), (1, 2))
        self.assertEqual(len(row["results"]), 4)  # the history is still sent


class SentimentScaleTests(KpiCase):
    def test_positive_neutral_negative_and_not_identified_points(self):
        # 100 + 50 - 100 + 0 = 50, over 4 naming answers = 12.5
        self.answer(text="Brand", named=True, sentiment="positive")
        self.answer(text="Brand", named=True, sentiment="neutral")
        self.answer(text="Brand", named=True, sentiment="negative")
        self.answer(text="Brand", named=True, sentiment="")
        self.assertEqual(self.kpis()["sentiment"]["value"], 12.5)

    def test_all_negative_reads_minus_100(self):
        self.answer(text="Brand", named=True, sentiment="negative")
        self.assertEqual(self.kpis()["sentiment"]["value"], -100.0)
