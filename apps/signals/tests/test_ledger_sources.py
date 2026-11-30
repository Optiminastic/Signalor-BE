"""Each source adapter, and the endpoint, against real rows.

What matters most: only the organization's own actions come back, only inside the
window, and a verified caller can never read another brand's ledger.
"""

from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, GeoImprovement, Recommendation, UserAction
from apps.github_agent.models import GithubFixJob, GithubInstallation
from apps.growth_agent.models import GrowthCycle, GrowthProgram, GrowthTask
from apps.organizations.models import Organization
from apps.signals.ledger import adapters
from apps.signals.ledger.types import Actor, Kind

OWNER = "owner@acme.com"


class _Fixtures(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.since = self.now - timedelta(days=90)
        self.org = Organization.objects.create(name="Acme", owner_email=OWNER, url="https://acme.com")
        self.other = Organization.objects.create(
            name="Other", owner_email="x@other.com", url="https://other.com"
        )
        self.run = AnalysisRun.objects.create(url="https://acme.com", organization=self.org, email=OWNER)
        self.other_run = AnalysisRun.objects.create(
            url="https://other.com", organization=self.other, email="x@other.com"
        )

    def _task(self, org, channel="satellite_content", status=GrowthTask.Status.DONE, days_ago=5, **kw):
        program, _ = GrowthProgram.objects.get_or_create(
            organization=org, defaults={"created_by_email": OWNER}
        )
        today = self.now.date()
        cycle = GrowthCycle.objects.create(
            program=program, starts_on=today, ends_on=today + timedelta(days=27)
        )
        task = GrowthTask.objects.create(
            cycle=cycle,
            week=1,
            scheduled_for=today,
            channel=channel,
            tactic="t",
            title="Trail shoes guide",
            status=status,
            **kw,
        )
        GrowthTask.objects.filter(pk=task.pk).update(updated_at=self.now - timedelta(days=days_ago))
        return task


class GrowthAdapterTests(_Fixtures):
    def test_done_tasks_for_this_org_inside_the_window(self):
        self._task(self.org, evidence_url="https://www.runnersdigest.co.uk/post")
        self._task(self.org, status=GrowthTask.Status.PLANNED)  # not taken yet
        self._task(self.org, days_ago=200)  # outside the window
        self._task(self.other)  # another brand
        actions = adapters.growth_actions(self.org, self.since)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].kind, Kind.SATELLITE_ARTICLE)
        self.assertEqual(actions[0].placed_on, "runnersdigest.co.uk")
        self.assertEqual(actions[0].actor, Actor.SIGNALOR)

    def test_channel_mapping_falls_back_to_outreach(self):
        self._task(self.org, channel="guest_outreach")
        self._task(self.org, channel="journalist_requests")
        kinds = sorted(a.kind for a in adapters.growth_actions(self.org, self.since))
        self.assertEqual(kinds, sorted([Kind.GUEST_POST, Kind.OUTREACH]))


class GithubAdapterTests(_Fixtures):
    def _job(self, org, run, status, **kw):
        inst, _ = GithubInstallation.objects.get_or_create(
            organization=org, defaults={"installation_id": 1000 + org.pk, "repo_full_name": "acme/site"}
        )
        return GithubFixJob.objects.create(installation=inst, analysis_run=run, status=status, **kw)

    def test_open_is_proposed_merged_is_live_others_skipped(self):
        rec = Recommendation.objects.create(
            analysis_run=self.run,
            pillar="schema",
            priority="high",
            title="Add FAQPage schema",
            description="d",
            action="a",
            category="schema",
        )
        self._job(
            self.org,
            self.run,
            GithubFixJob.Status.MERGED,
            recommendation_id=rec.pk,
            pr_number=41,
            finding_codes=["faq_schema_missing"],
        )
        self._job(self.org, self.run, GithubFixJob.Status.OPEN, finding_codes=["robots_blocks_ai"])
        self._job(self.org, self.run, GithubFixJob.Status.FAILED)
        self._job(self.other, self.other_run, GithubFixJob.Status.MERGED)
        by_status = {a.status: a for a in adapters.github_actions(self.org, self.since)}
        self.assertEqual(set(by_status), {"merged", "open"})
        merged, opened = by_status["merged"], by_status["open"]
        self.assertEqual(
            (merged.title, merged.kind, merged.live_detail),
            ("Add FAQPage schema", Kind.SCHEMA_FIX, "PR #41 merged"),
        )
        self.assertIsNone(opened.live_at)
        self.assertEqual((opened.title, opened.kind), ("Fix: robots_blocks_ai", Kind.TECHNICAL_FIX))


class AutoFixAndClientAdapterTests(_Fixtures):
    def test_applied_auto_fixes_only(self):
        GeoImprovement.objects.create(
            analysis_run=self.run,
            provider="shopify",
            improvement_type="schema_markup",
            status="applied",
            resource_title="Trail shoe",
            applied_at=self.now - timedelta(days=3),
        )
        GeoImprovement.objects.create(
            analysis_run=self.run, provider="shopify", improvement_type="meta_title", status="failed"
        )
        actions = adapters.auto_fix_actions(self.org, self.since)
        self.assertEqual(len(actions), 1)
        self.assertEqual((actions[0].kind, actions[0].title), (Kind.SCHEMA_FIX, "Schema Markup: Trail shoe"))

    def test_completed_client_tasks_are_client_actions(self):
        done = self.now - timedelta(days=4)
        UserAction.objects.create(
            user_email=OWNER,
            analysis_run=self.run,
            action_type="add_llms_txt",
            title="Create llms.txt",
            status="completed",
            completed_at=done,
        )
        UserAction.objects.create(
            user_email=OWNER, analysis_run=self.run, action_type="add_faq", title="Pending", status="pending"
        )
        UserAction.objects.create(
            user_email="x@other.com",
            analysis_run=self.other_run,
            action_type="add_faq",
            title="Theirs",
            status="completed",
            completed_at=done,
        )
        actions = adapters.client_actions(self.org, self.since)
        self.assertEqual(
            [(a.title, a.kind, a.actor) for a in actions],
            [("Create llms.txt", Kind.TECHNICAL_FIX, Actor.CLIENT)],
        )


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class ActionLedgerViewTests(_Fixtures):
    def _get(self, slug, email, **params):
        with mock.patch("core.auth.identity.verified_email", return_value=email):
            return self.client.get(f"/api/signals/runs/s/{slug}/actions/", params)

    def test_owner_gets_their_ledger(self):
        self._task(self.org, evidence_url="https://pacelab.io/post", days_ago=20)
        resp = self._get(self.run.slug, OWNER)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["days"], 90)
        sources = body["sources"]
        self.assertEqual(
            set(sources),
            {"growth_task", "github_fix", "auto_fix", "user_action", "tracker", "citations", "visits"},
        )
        self.assertFalse(sources.pop("visits"))  # no tracker sending visits for this brand
        self.assertTrue(all(sources.values()))
        [action] = body["actions"]
        self.assertEqual(
            (action["kind"], action["placed_on"], action["result"]),
            ("satellite_article", "pacelab.io", "unknown"),
        )

    def test_another_brands_verified_caller_gets_404(self):
        self._task(self.org)
        resp = self._get(self.run.slug, "x@other.com")
        self.assertEqual(resp.status_code, 404)
        self.assertNotIn("actions", resp.json())

    def test_days_is_clamped(self):
        self.assertEqual(self._get(self.run.slug, OWNER, days="5000").json()["days"], 365)
