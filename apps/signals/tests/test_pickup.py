"""Plan > AI pickup forecast: the maths, the confidence rules and the endpoint."""

from datetime import UTC, datetime, timedelta
from datetime import timezone as dt_tz
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, CrawlerHit, PromptCitation, PromptResult, PromptTrack
from apps.organizations.models import Organization
from apps.signals.pickup import service, stats
from apps.signals.pickup.views import _paths

T0 = datetime(2026, 11, 1, tzinfo=UTC)


def d(n: float) -> datetime:
    return T0 + timedelta(days=n)


class StatsTests(SimpleTestCase):
    def test_bot_groups(self):
        self.assertEqual(stats.group_of("oai-searchbot"), "answer")
        self.assertEqual(stats.group_of("perplexity-user"), "answer")
        self.assertEqual(stats.group_of("gptbot"), "training")

    def test_median_and_p75(self):
        self.assertEqual(stats.median([5, 1, 3]), 3)
        self.assertEqual(stats.median([1, 2, 3, 4]), 2.5)
        self.assertEqual(stats.p75([1, 2, 3, 4]), 3)
        self.assertIsNone(stats.median([]))

    def test_recrawl_gaps_per_path_ignoring_same_day_repeats(self):
        hits = [("/a", d(0)), ("/a", d(0.2)), ("/a", d(4)), ("/b", d(1)), ("/b", d(3)), ("/b", d(200))]
        self.assertEqual(stats.recrawl_gaps(hits), [3.8, 2.0])  # same-day repeat and 197-day gap dropped

    def test_first_crawl_after_going_live(self):
        hits = [("/a", d(-1)), ("/a", d(3)), ("/b", d(10))]
        self.assertEqual(
            stats.first_crawl_delays([("/a", d(0)), ("/b", d(2)), ("/c", d(0))], hits), [3.0, 8.0]
        )

    def test_citation_lag_from_latest_prior_crawl_and_uncrawled_counted(self):
        hits = [("/a", d(0)), ("/a", d(5))]
        lags, uncrawled = stats.citation_lags([("/a", d(7)), ("/b", d(3)), ("/a", d(-2))], hits)
        self.assertEqual((lags, uncrawled), ([2.0], 2))

    def test_confidence_rules(self):
        crawl = stats.crawl_wait([2, 3, 4, 5, 6], [], "answer_recrawl")
        cite = stats.citation_lag([1, 2, 3, 4, 5])
        self.assertEqual(
            stats.forecast(crawl, cite), {"min_days": 7, "max_days": 9, "confidence": "measured"}
        )
        partial = stats.forecast(crawl, stats.citation_lag([1]))
        self.assertEqual(partial, {"min_days": 11, "max_days": 12, "confidence": "partial"})  # 4 + default 7
        none = stats.forecast(stats.crawl_wait([1], [2], "x"), cite)
        self.assertEqual(none, {"min_days": 14, "max_days": 21, "confidence": "estimate"})

    def test_crawl_wait_falls_back_to_half_the_recrawl_interval(self):
        part = stats.crawl_wait([1], [8, 8, 10, 10, 12], "answer_recrawl")
        self.assertEqual((part.median, part.source), (5.0, "answer_recrawl"))


class _Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", owner_email="o@b.co", url="https://b.co")
        self.run = AnalysisRun.objects.create(
            url="https://b.co", organization=self.org, email="o@b.co", status="complete"
        )
        self.now = timezone.now()

    def hit(self, bot, path, days_ago):
        CrawlerHit.objects.create(
            organization=self.org,
            bot=bot,
            path=path,
            user_agent=bot,
            hit_at=self.now - timedelta(days=days_ago),
        )

    def cite(self, url, days_ago):
        track = PromptTrack.objects.create(analysis_run=self.run, prompt_text=f"q {url} {days_ago}")
        result = PromptResult.objects.create(prompt_track=track, engine="chatgpt")
        PromptResult.objects.filter(pk=result.pk).update(checked_at=self.now - timedelta(days=days_ago))
        PromptCitation.objects.create(prompt_result=result, url=url, domain="b.co", is_brand=True)


class ComputeTests(_Base):
    def compute(self, lives=()):
        with mock.patch.object(service, "_lives", return_value=list(lives)):
            return service.compute(self.org, ["/guides/a", "/never"], now=self.now)

    def test_no_crawler_data_is_an_estimate_not_zero(self):
        out = self.compute()
        self.assertEqual(
            (out["telemetry"], out["forecast"]["confidence"], out["forecast"]["min_days"]),
            (False, "estimate", 14),
        )

    def test_measured_from_answer_bot_recrawls_and_citations(self):
        for i, path in enumerate(["/guides/a", "/guides/b", "/guides/c", "/guides/d", "/guides/e"]):
            for ago in (40, 30, 20):  # every 10 days
                self.hit("oai-searchbot", path, ago - i * 0.1)
            self.cite(f"https://b.co{path}", 17 - i * 0.1)  # 3 days after the 20-days-ago crawl
        self.hit("gptbot", "/guides/a", 5)
        out = self.compute()
        self.assertEqual(out["parts"]["crawl_wait"]["source"], "answer_recrawl")
        self.assertEqual(out["parts"]["crawl_wait"]["median"], 5.0)  # half of a 10-day interval
        self.assertEqual(out["parts"]["citation_lag"]["median"], 3.0)
        self.assertEqual(out["forecast"], {"min_days": 8, "max_days": 8, "confidence": "measured"})
        self.assertEqual(out["bots"]["answer"]["bots"], ["oai-searchbot"])
        paths = {p["path"]: p for p in out["paths"]}
        self.assertIsNotNone(paths["/guides/a"]["last_training_crawl"])
        self.assertIsNone(paths["/never"]["last_answer_crawl"])

    def test_training_only_falls_back_to_training_recrawl(self):
        for path in ["/a", "/b", "/c", "/d", "/e"]:
            for ago in (60, 40, 20):
                self.hit("gptbot", path, ago)
        out = self.compute()
        self.assertEqual(
            (out["parts"]["crawl_wait"]["source"], out["forecast"]["confidence"]),
            ("training_recrawl", "partial"),
        )

    def test_live_dates_win_over_recrawl_intervals(self):
        lives = [(f"/p{i}", self.now - timedelta(days=30)) for i in range(5)]
        for i in range(5):
            self.hit("perplexitybot", f"/p{i}", 28)  # 2 days after going live
        out = self.compute(lives)
        self.assertEqual(
            (out["parts"]["crawl_wait"]["source"], out["parts"]["crawl_wait"]["median"]),
            ("live_to_first_crawl", 2.0),
        )


class PathParsingTests(SimpleTestCase):
    def test_paths_are_site_paths_deduped_and_capped(self):
        raw = ",".join(["/a", "/a", "https://evil.com/x", "b", " /c "] + [f"/p{i}" for i in range(30)])
        out = _paths(raw)
        self.assertEqual(out[:2], ["/a", "/c"])
        self.assertEqual(len(out), service.MAX_PATHS)


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class ApiTests(_Base):
    def call(self, email="o@b.co", query=""):
        with mock.patch("core.auth.identity.verified_email", return_value=email):
            return self.client.get(f"/api/signals/runs/s/{self.run.slug}/pickup/{query}")

    def test_endpoint_returns_the_forecast_and_is_scoped(self):
        res = self.call(query="?paths=/guides/a")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["forecast"]["confidence"], "estimate")
        self.assertEqual(body["paths"][0]["path"], "/guides/a")
        self.assertEqual(self.call(email="x@evil.com").status_code, 404)
