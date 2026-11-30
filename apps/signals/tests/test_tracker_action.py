"""Installing tracking is an action in the ledger, and AI-referred visits are summed
for the Outcomes strip."""

from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.analyzer.models import AnalysisRun
from apps.github_agent.models import GithubFixJob, GithubInstallation
from apps.organizations.models import Organization
from apps.signals.ledger import adapters
from apps.signals.models import TrackedVisit, TrackerSite

OWNER = "owner@brand.co.uk"


class _Base(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.since = self.now - timedelta(days=90)
        self.org = Organization.objects.create(name="Brand", owner_email=OWNER, url="https://brand.co.uk")
        self.run = AnalysisRun.objects.create(url="https://brand.co.uk", organization=self.org, email=OWNER)

    def install_pr(self, status=GithubFixJob.Status.OPEN):
        inst = GithubInstallation.objects.create(
            organization=self.org, installation_id=77, repo_full_name="b/site"
        )
        return GithubFixJob.objects.create(
            installation=inst,
            analysis_run=self.run,
            status=status,
            finding_codes=["signals_tracking_missing"],
            pr_number=9,
            pr_url="https://github.com/b/site/pull/9",
        )


class TrackerActionTests(_Base):
    def test_no_tracker_no_action(self):
        self.assertEqual(adapters.tracker_actions(self.org, self.since), [])

    def test_pending_install_is_a_waiting_client_action(self):
        TrackerSite.objects.create(organization=self.org)
        [a] = adapters.tracker_actions(self.org, self.since)
        self.assertEqual(
            (a.title, a.status, a.actor, a.live_at),
            ("Install Signalor visit tracking", "awaiting_install", "client", None),
        )

    def test_the_install_pr_is_the_tracker_action_not_a_second_github_action(self):
        TrackerSite.objects.create(organization=self.org)
        self.install_pr()
        [a] = adapters.tracker_actions(self.org, self.since)
        self.assertEqual(
            (a.status, a.actor, a.evidence_url), ("pr_open", "signalor", "https://github.com/b/site/pull/9")
        )
        self.assertEqual(adapters.github_actions(self.org, self.since), [])

    def test_live_from_the_first_visit_and_dropped_once_outside_the_window(self):
        site = TrackerSite.objects.create(organization=self.org, first_event_at=self.now - timedelta(days=3))
        [a] = adapters.tracker_actions(self.org, self.since)
        self.assertEqual((a.status, a.live_detail), ("receiving", "First visit received"))
        site.first_event_at = self.now - timedelta(days=200)
        site.save()
        self.assertEqual(adapters.tracker_actions(self.org, self.since), [])


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class AiVisitsSummaryTests(_Base):
    def get(self):
        with mock.patch("core.auth.identity.verified_email", return_value=OWNER):
            return self.client.get(f"/api/signals/runs/s/{self.run.slug}/actions/").json()

    def test_ai_visits_are_null_without_a_tracker(self):
        self.assertIsNone(self.get()["summary"]["ai_visits"])

    def test_ai_visits_total_and_per_engine(self):
        site = TrackerSite.objects.create(organization=self.org, first_event_at=self.now)
        for engine, n in (("ChatGPT", 3), ("Perplexity", 1)):
            for _ in range(n):
                TrackedVisit.objects.create(
                    site=site,
                    visitor_hash="h",
                    started_at=self.now,
                    last_seen_at=self.now,
                    source="ai",
                    source_detail=engine,
                )
        TrackedVisit.objects.create(
            site=site, visitor_hash="h", started_at=self.now, last_seen_at=self.now, source="search"
        )
        ai = self.get()["summary"]["ai_visits"]
        self.assertEqual(ai["total"], 4)
        self.assertEqual(
            ai["by_engine"], [{"engine": "ChatGPT", "visits": 3}, {"engine": "Perplexity", "visits": 1}]
        )
