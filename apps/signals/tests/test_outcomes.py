"""The outcome engine (epic Feature 8): deterministic results for fixes and content."""

from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, CrawlerHit, UserAction
from apps.organizations.models import Organization
from apps.signals.ledger.types import Actor, Kind, LedgerAction, Result
from apps.signals.models import ActionOutcome
from apps.signals.outcomes import classify, overlaps

NOW = timezone.now()


def action(
    source_id=1, kind=Kind.SCHEMA_FIX, days_live=40, target="https://brand.co.uk/pricing", title="Fix"
):
    live = NOW - timedelta(days=days_live)
    return LedgerAction(
        source="user_action",
        source_id=source_id,
        kind=kind,
        title=title,
        actor=Actor.CLIENT,
        status="completed",
        at=live,
        live_at=live,
        target_url=target,
    )


def row(signal, before, d14=None, d30=None):
    return {
        "signal": f"{signal} / day",
        "baseline": before,
        "after": {"7": d14, "14": d14, "30": d30, "90": None},
    }


class ClassifierTests(SimpleTestCase):
    def test_a_real_lift_with_nothing_else_around_is_likely(self):
        v = classify(action(), [row("AI citations of this page", 0.3, d14=0.9, d30=1.1)], [], NOW)
        self.assertEqual((v.result, v.window, v.before, v.after), (Result.LIKELY, 30, 0.3, 1.1))
        self.assertIn("AI citations of this page rose from 0.3 to 1.1 a day", v.why)

    def test_noise_is_no_change(self):
        rows = [
            row("AI crawler requests to this page", 4.0, d30=4.6),
            row("AI citations of this page", 1.0, d30=1.1),
        ]
        self.assertEqual(classify(action(), rows, [], NOW).result, Result.FLAT)

    def test_a_zero_baseline_needs_at_least_point_two_a_day(self):
        self.assertEqual(classify(action(), [row("x", 0.0, d30=0.1)], [], NOW).result, Result.FLAT)
        self.assertEqual(classify(action(), [row("x", 0.0, d30=0.2)], [], NOW).result, Result.LIKELY)

    def test_the_14_day_window_is_used_until_30_has_passed(self):
        v = classify(action(days_live=20), [row("x", 0.0, d14=0.5)], [], NOW)
        self.assertEqual((v.result, v.window), (Result.LIKELY, 14))

    def test_too_young_waits_and_nothing_measured_is_unknown(self):
        self.assertEqual(
            classify(action(days_live=10), [row("x", 0.0, d14=None)], [], NOW).result, Result.WAITING
        )
        unmeasured = {
            "signal": "x / day",
            "baseline": None,
            "after": {"7": None, "14": None, "30": None, "90": None},
        }
        self.assertEqual(classify(action(), [unmeasured], [], NOW).result, Result.UNKNOWN)

    def test_an_overlapping_action_makes_a_lift_mixed_and_is_named(self):
        other = action(source_id=2, days_live=38, title="Answer blocks on pricing")
        v = classify(action(), [row("x", 0.0, d30=1.0)], [other], NOW)
        self.assertEqual(v.result, Result.MIXED)
        self.assertIn('"Answer blocks on pricing"', v.why)


class OverlapTests(SimpleTestCase):
    def test_same_page_or_site_wide_overlaps_a_different_page_does_not(self):
        me = action()
        same = action(source_id=2, days_live=35)
        site_wide = action(source_id=3, days_live=35, target="https://brand.co.uk")
        other_page = action(source_id=4, days_live=35, target="https://brand.co.uk/about")
        backlink = action(source_id=5, days_live=35, kind=Kind.SATELLITE_ARTICLE)
        found = {a.source_id for a in overlaps(me, [same, site_wide, other_page, backlink], 30)}
        self.assertEqual(found, {2, 3})

    def test_timing_a_week_before_until_the_end_of_the_window(self):
        me = action(days_live=40)
        too_early = action(source_id=2, days_live=50)
        too_late = action(source_id=3, days_live=5)
        just_before = action(source_id=4, days_live=45)
        self.assertEqual({a.source_id for a in overlaps(me, [too_early, too_late, just_before], 30)}, {4})


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class CommandAndLedgerTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Brand", owner_email="o@brand.co.uk", url="https://brand.co.uk"
        )
        self.run = AnalysisRun.objects.create(
            url="https://brand.co.uk", organization=self.org, email="o@brand.co.uk"
        )
        self.live = NOW - timedelta(days=40)
        self.fix = UserAction.objects.create(
            user_email="o@brand.co.uk",
            analysis_run=self.run,
            action_type="add_llms_txt",
            title="Create llms.txt",
            status="completed",
            completed_at=self.live,
        )
        CrawlerHit.objects.create(
            organization=self.org, bot="gptbot", path="/", hit_at=self.live - timedelta(days=5)
        )
        for d in range(30):  # 2 crawls a day after
            for _ in range(2):
                CrawlerHit.objects.create(
                    organization=self.org,
                    bot="gptbot",
                    path="/",
                    hit_at=self.live + timedelta(days=d, hours=1),
                )

    def test_the_command_judges_and_stores_once_and_the_ledger_shows_it(self):
        for _ in range(2):
            call_command("run_signals_outcomes", "--org", str(self.org.id), stdout=mock.MagicMock())
        outcome = ActionOutcome.objects.get()
        self.assertEqual(
            (outcome.action_id, outcome.result, outcome.window_days),
            (f"user_action:{self.fix.id}", "likely", 30),
        )
        with mock.patch("core.auth.identity.verified_email", return_value="o@brand.co.uk"):
            actions = self.client.get(f"/api/signals/runs/s/{self.run.slug}/actions/").json()["actions"]
        shown = next(a for a in actions if a["id"] == outcome.action_id)
        self.assertEqual(shown["result"], "likely")
        self.assertIn("rose from", shown["why"])

    def test_young_actions_are_not_judged(self):
        UserAction.objects.filter(pk=self.fix.pk).update(completed_at=NOW - timedelta(days=3))
        call_command("run_signals_outcomes", "--org", str(self.org.id), stdout=mock.MagicMock())
        self.assertFalse(ActionOutcome.objects.exists())
