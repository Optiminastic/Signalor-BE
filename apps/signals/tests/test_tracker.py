"""The owned tracker end to end: ingest, attribution, privacy, rate limits, the
settings endpoint, ledger traffic and rollups."""

import json
from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.analyzer.models import AnalysisRun
from apps.growth_agent.models import GrowthCycle, GrowthProgram, GrowthTask
from apps.organizations.models import Organization
from apps.signals.collect.throttles import CollectIPThrottle, CollectSiteThrottle
from apps.signals.management.commands.run_signals_rollup import expire_raw, rebuild_day
from apps.signals.models import TrackedDaily, TrackedPageview, TrackedVisit, TrackerSite
from apps.signals.tagging import placement_token, tag_link

OWNER = "owner@brand.co.uk"
CHROME = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
IP = "203.0.113.9"
LOCMEM = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "signals-tests"}
}


class _Tracker(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.org = Organization.objects.create(name="Brand", owner_email=OWNER, url="https://www.brand.co.uk")
        self.run = AnalysisRun.objects.create(url="https://brand.co.uk", organization=self.org, email=OWNER)
        self.site = TrackerSite.objects.create(organization=self.org)

    def event(self, **kw):
        return {"id": str(uuid4()), "type": "pageview", "url": "https://brand.co.uk/", "referrer": "", **kw}

    def post(self, *events, key=None, origin="https://brand.co.uk", ua=CHROME, raw=None):
        body = raw if raw is not None else json.dumps({"site": key or self.site.key, "events": list(events)})
        return self.client.post(
            "/api/signals/collect/",
            body,
            content_type="text/plain",
            HTTP_ORIGIN=origin,
            HTTP_USER_AGENT=ua,
            REMOTE_ADDR=IP,
        )

    def satellite_task(self, evidence_url="https://pacelab.io/carbon-plates"):
        program = GrowthProgram.objects.create(organization=self.org, created_by_email=OWNER)
        cycle = GrowthCycle.objects.create(
            program=program, starts_on=self.now.date(), ends_on=self.now.date()
        )
        return GrowthTask.objects.create(
            cycle=cycle,
            week=1,
            scheduled_for=self.now.date(),
            channel="satellite_content",
            tactic="t",
            title="Carbon plates",
            status="done",
            evidence_url=evidence_url,
            verified_at=self.now - timedelta(days=10),
        )


class IngestTests(_Tracker):
    def test_a_pageview_from_the_brands_site_is_stored_without_personal_data(self):
        resp = self.post(
            self.event(url="https://brand.co.uk/trail?email=me@x.com", referrer="https://chatgpt.com/")
        )
        self.assertEqual(resp.status_code, 204)
        visit = TrackedVisit.objects.get()
        self.assertEqual(
            (visit.source, visit.source_detail, visit.device, visit.browser),
            ("ai", "ChatGPT", "desktop", "Chrome"),
        )
        self.assertEqual(visit.landing_path, "/trail")  # never the query string
        self.assertEqual(TrackedPageview.objects.get().path, "/trail")
        stored = json.dumps(list(TrackedVisit.objects.values()), default=str)
        self.assertNotIn(IP, stored)
        self.assertNotIn("Windows NT", stored)
        self.site.refresh_from_db()
        self.assertIsNotNone(self.site.first_event_at)

    def test_refusals_store_nothing_and_never_reveal_a_valid_key(self):
        cases = {
            "unknown key": {"key": "nosuchkey1"},
            "another site": {"origin": "https://evil.example"},
            "a bot": {"ua": "Mozilla/5.0 (compatible; GPTBot/1.2)"},
        }
        for label, kw in cases.items():
            with self.subTest(label):
                self.assertEqual(self.post(self.event(), **kw).status_code, 204)
        TrackerSite.objects.filter(pk=self.site.pk).update(is_active=False)
        self.assertEqual(self.post(self.event()).status_code, 204)
        self.assertFalse(TrackedVisit.objects.exists())

    def test_malformed_bodies_get_400(self):
        self.assertEqual(self.post(raw="not json").status_code, 400)
        self.assertEqual(self.post(self.event(url="javascript:alert(1)")).status_code, 400)

    def test_subdomains_and_listed_extra_domains_may_send(self):
        self.site.extra_domains = ["brand-shop.com"]
        self.site.save()
        self.post(self.event(), origin="https://shop.brand.co.uk")
        self.post(self.event(), origin="https://brand-shop.com")
        self.assertEqual(TrackedPageview.objects.count(), 2)

    def test_a_resent_event_is_stored_once(self):
        e = self.event()
        self.post(e)
        self.post(e)
        self.assertEqual(TrackedPageview.objects.count(), 1)

    def test_pages_within_30_minutes_are_one_visit_and_engagement_adds_up(self):
        first = self.event(referrer="https://news.ycombinator.com/")
        self.post(first)
        self.post(self.event(url="https://brand.co.uk/pricing"))
        self.post({"id": str(uuid4()), "type": "engage", "pv": first["id"], "seconds": 30, "scroll": 60})
        self.post({"id": str(uuid4()), "type": "engage", "pv": first["id"], "seconds": 45, "scroll": 40})
        visit = TrackedVisit.objects.get()
        self.assertEqual((visit.pageviews, visit.engaged_seconds, visit.source), (2, 45, "referral"))
        page = TrackedPageview.objects.get(event_id=first["id"])
        self.assertEqual((page.seconds_visible, page.max_scroll), (45, 60))

    def test_a_tagged_satellite_link_credits_its_task(self):
        task = self.satellite_task()
        url = tag_link(
            "https://brand.co.uk/racing",
            token=placement_token("growth_task", task.id),
            source_site="https://pacelab.io",
        )
        self.post(self.event(url=url, referrer="https://pacelab.io/"))
        visit = TrackedVisit.objects.get()
        self.assertEqual(
            (visit.source, visit.action_id, visit.tagged), ("placement", f"growth_task:{task.id}", True)
        )

    def test_a_guest_post_site_is_credited_by_its_referrer(self):
        task = self.satellite_task(evidence_url="https://healthyfeetblog.com/flat-feet")
        self.post(self.event(referrer="https://healthyfeetblog.com/"))
        visit = TrackedVisit.objects.get()
        self.assertEqual(
            (visit.source, visit.action_id, visit.tagged), ("backlink", f"growth_task:{task.id}", False)
        )


@override_settings(CACHES=LOCMEM)
class RateLimitTests(_Tracker):
    def test_past_the_per_ip_limit_the_answer_is_429_with_retry_after(self):
        rates = {"signals_collect_ip": "2/minute", "signals_collect_site": "100/minute"}
        with (
            mock.patch.object(CollectIPThrottle, "THROTTLE_RATES", rates),
            mock.patch.object(CollectSiteThrottle, "THROTTLE_RATES", rates),
        ):
            codes = [self.post(self.event()).status_code for _ in range(3)]
            last = self.post(self.event())
        self.assertEqual(codes, [204, 204, 429])
        self.assertIn("Retry-After", last.headers)


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class SettingsAndLedgerTests(_Tracker):
    def get(self, path, email=OWNER):
        with mock.patch("core.auth.identity.verified_email", return_value=email):
            return self.client.get(path)

    def test_the_owner_gets_the_key_and_snippet_another_brand_gets_404(self):
        body = self.get(f"/api/signals/runs/s/{self.run.slug}/tracker/").json()
        self.assertEqual(body["site_key"], self.site.key)
        self.assertIn(f'data-site="{self.site.key}"', body["script_tag"])
        self.assertIn("/api/signals/s.js", body["script_tag"])
        self.assertFalse(body["receiving"])
        self.assertEqual(
            self.get(f"/api/signals/runs/s/{self.run.slug}/tracker/", "x@evil.com").status_code, 404
        )

    def ledger_action(self):
        """The backlink action (the tracker install is listed as its own action too)."""
        actions = self.get(f"/api/signals/runs/s/{self.run.slug}/actions/").json()["actions"]
        return next(a for a in actions if a["id"].startswith("growth_task:"))

    def test_backlink_visits_fill_the_ledger_and_make_it_direct(self):
        task = self.satellite_task()
        url = tag_link(
            "https://brand.co.uk/",
            token=placement_token("growth_task", task.id),
            source_site="https://pacelab.io",
        )
        self.post(self.event(url=url))
        action = self.ledger_action()
        self.assertEqual(
            (action["traffic"]["visits"], action["traffic"]["clicks"], action["result"]), (1, 1, "direct")
        )

    def test_measured_zero_is_zero_and_no_tracker_is_unknown(self):
        self.satellite_task()
        self.assertIsNone(self.ledger_action()["traffic"]["visits"])  # tracker never sent anything
        self.post(self.event())  # tracker live, but no visit through this backlink
        action = self.ledger_action()
        self.assertEqual((action["traffic"]["visits"], action["result"]), (0, "unknown"))


class RollupTests(_Tracker):
    def visit(self, days_ago, action_id="", tagged=False):
        at = self.now - timedelta(days=days_ago)
        return TrackedVisit.objects.create(
            site=self.site,
            visitor_hash=uuid4().hex,
            started_at=at,
            last_seen_at=at,
            source="placement",
            action_id=action_id,
            tagged=tagged,
            pageviews=2,
            engaged_seconds=30,
        )

    def test_a_day_is_rebuilt_idempotently(self):
        self.visit(0, "growth_task:1", tagged=True)
        self.visit(0, "growth_task:1")
        for _ in range(2):
            rebuild_day(self.site, self.now.date())
        row = TrackedDaily.objects.get()
        self.assertEqual((row.visits, row.tagged_visits, row.pageviews, row.engaged_seconds), (2, 1, 4, 60))

    def test_raw_visits_expire_after_90_days_but_totals_stay(self):
        old = self.visit(120, "growth_task:1")
        rebuild_day(self.site, old.started_at.date())
        self.assertEqual(expire_raw(self.now), 1)
        self.assertTrue(TrackedDaily.objects.filter(action_id="growth_task:1").exists())

    def test_the_command_runs(self):
        TrackerSite.objects.filter(pk=self.site.pk).update(first_event_at=self.now)
        self.visit(0)
        call_command("run_signals_rollup", "--days", "1", stdout=mock.MagicMock())
        self.assertEqual(TrackedDaily.objects.count(), 1)


class ScriptTests(TestCase):
    def test_the_script_is_served_with_a_cache_header(self):
        resp = self.client.get("/api/signals/s.js")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("javascript", resp["Content-Type"])
        self.assertIn("max-age=3600", resp["Cache-Control"])
        self.assertIn("globalPrivacyControl", resp.content.decode())
