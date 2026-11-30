"""Before vs after for one action (epic Feature 7): daily averages before it went live
and in each window that has fully passed; null when a signal isn't measured."""

from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, CrawlerHit, PromptCitation, PromptResult, PromptTrack
from apps.organizations.models import Organization
from apps.signals.ledger.types import Actor, Kind, LedgerAction
from apps.signals.models import TrackedVisit, TrackerSite
from apps.signals.windows import window_rows

OWNER = "owner@brand.co.uk"
ARTICLE = "https://pacelab.io/carbon-plates"


class _Base(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.live = self.now - timedelta(days=20)
        self.org = Organization.objects.create(name="Brand", owner_email=OWNER, url="https://brand.co.uk")
        self.run = AnalysisRun.objects.create(url="https://brand.co.uk", organization=self.org, email=OWNER)

    def action(self, kind=Kind.SATELLITE_ARTICLE, target="https://brand.co.uk", evidence=ARTICLE, live=True):
        return LedgerAction(
            source="growth_task",
            source_id=1,
            kind=kind,
            title="t",
            actor=Actor.SIGNALOR,
            status="done",
            at=self.live,
            live_at=self.live if live else None,
            target_url=target,
            evidence_url=evidence,
        )

    def rows(self, action):
        return {r["signal"]: r for r in window_rows(self.org, action, self.now)}


class BacklinkWindowsTests(_Base):
    def test_visits_and_citations_before_and_in_passed_windows(self):
        site = TrackerSite.objects.create(organization=self.org, first_event_at=self.now)
        for days_after in (0, 1, 2, 3, 4, 5, 6):  # one visit a day in the first week
            at = self.live + timedelta(days=days_after, hours=1)
            TrackedVisit.objects.create(
                site=site,
                visitor_hash="h",
                started_at=at,
                last_seen_at=at,
                source="placement",
                action_id="growth_task:1",
            )
        track = PromptTrack.objects.create(analysis_run=self.run, prompt_text="best carbon shoes")
        result = PromptResult.objects.create(prompt_track=track, engine="chatgpt")
        PromptResult.objects.filter(pk=result.pk).update(checked_at=self.live + timedelta(days=3))
        PromptCitation.objects.create(prompt_result=result, url=ARTICLE, domain="pacelab.io")

        rows = self.rows(self.action())
        visits = rows["Visits through this link / day"]
        self.assertEqual(visits["baseline"], 0.0)
        self.assertEqual((visits["after"]["7"], visits["after"]["14"]), (1.0, 0.5))
        self.assertIsNone(visits["after"]["30"])  # live 20 days ago: not passed yet
        self.assertEqual(rows["AI citations of the article / day"]["after"]["7"], round(1 / 7, 1))

    def test_no_tracker_means_unknown_not_zero(self):
        visits = self.rows(self.action())["Visits through this link / day"]
        self.assertIsNone(visits["baseline"])
        self.assertTrue(all(v is None for v in visits["after"].values()))

    def test_nothing_before_it_goes_live(self):
        self.assertEqual(window_rows(self.org, self.action(live=False), self.now), [])


class SiteWideFixTests(_Base):
    def test_crawler_requests_before_and_after_a_site_wide_fix(self):
        for days_before in range(1, 11):  # 10 crawls in the 30 days before
            CrawlerHit.objects.create(
                organization=self.org, bot="gptbot", path="/", hit_at=self.live - timedelta(days=days_before)
            )
        for days_after in range(7):  # 3 a day in the first week after
            for _ in range(3):
                CrawlerHit.objects.create(
                    organization=self.org,
                    bot="gptbot",
                    path="/x",
                    hit_at=self.live + timedelta(days=days_after, hours=2),
                )
        rows = self.rows(self.action(kind=Kind.TECHNICAL_FIX, evidence=""))
        crawls = rows["AI crawler requests to your site / day"]
        self.assertEqual((crawls["baseline"], crawls["after"]["7"]), (round(10 / 30, 1), 3.0))

    def test_a_page_fix_counts_only_that_page(self):
        CrawlerHit.objects.create(
            organization=self.org, bot="gptbot", path="/pricing", hit_at=self.live + timedelta(days=1)
        )
        CrawlerHit.objects.create(
            organization=self.org, bot="gptbot", path="/other", hit_at=self.live + timedelta(days=1)
        )
        rows = self.rows(self.action(kind=Kind.SCHEMA_FIX, target="https://brand.co.uk/pricing", evidence=""))
        self.assertEqual(rows["AI crawler requests to this page / day"]["after"]["7"], round(1 / 7, 1))

    def test_no_crawler_telemetry_is_unknown(self):
        rows = self.rows(self.action(kind=Kind.TECHNICAL_FIX, evidence=""))
        self.assertIsNone(rows["AI crawler requests to your site / day"]["baseline"])


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class EndpointTests(_Base):
    def get(self, action_id, email=OWNER):
        with mock.patch("core.auth.identity.verified_email", return_value=email):
            return self.client.get(f"/api/signals/runs/s/{self.run.slug}/actions/{action_id}/windows/")

    def test_a_tracker_action_returns_rows_and_strangers_get_404(self):
        site = TrackerSite.objects.create(organization=self.org, first_event_at=self.now - timedelta(days=10))
        resp = self.get(f"tracker:{site.id}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["windows"]), 3)
        self.assertEqual(self.get("growth_task:999").status_code, 404)
        self.assertEqual(self.get(f"tracker:{site.id}", "x@evil.com").status_code, 404)
