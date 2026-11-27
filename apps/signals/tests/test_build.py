"""The ledger's rules without a database: merging, capping, failing sources, results."""

from datetime import UTC, datetime, timedelta
from unittest import TestCase

from apps.signals.ledger import build
from apps.signals.ledger.types import Actor, Kind, LedgerAction, Result

NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)


def action(source_id: int, days_ago: float, live: bool = True, **kw) -> LedgerAction:
    at = NOW - timedelta(days=days_ago)
    defaults = {
        "source": "growth_task",
        "source_id": source_id,
        "kind": Kind.SATELLITE_ARTICLE,
        "title": f"Action {source_id}",
        "actor": Actor.SIGNALOR,
        "status": "done",
        "at": at,
        "live_at": at if live else None,
    }
    return LedgerAction(**{**defaults, **kw})


class ClampDaysTests(TestCase):
    def test_defaults_and_bounds(self):
        self.assertEqual(build.clamp_days(None), 90)
        self.assertEqual(build.clamp_days("abc"), 90)
        self.assertEqual(build.clamp_days("0"), 1)
        self.assertEqual(build.clamp_days("9999"), 365)
        self.assertEqual(build.clamp_days("30"), 30)


class BuildLedgerTests(TestCase):
    def test_merges_sources_newest_first(self):
        ledger = build.build_ledger(
            None,
            NOW,
            {"a": lambda o, s: [action(1, 10)], "b": lambda o, s: [action(2, 1), action(3, 30)]},
        )
        self.assertEqual([a.source_id for a in ledger.actions], [2, 1, 3])
        self.assertEqual(ledger.sources, {"a": True, "b": True})

    def test_a_failing_source_is_reported_not_raised(self):
        def broken(org, since):
            raise RuntimeError("table missing")

        with self.assertLogs("apps.signals.ledger.build", level="ERROR"):
            ledger = build.build_ledger(None, NOW, {"ok": lambda o, s: [action(1, 2)], "broken": broken})
        self.assertEqual(len(ledger.actions), 1)
        self.assertEqual(ledger.sources, {"ok": True, "broken": False})

    def test_caps_the_list(self):
        many = [action(i, i / 100) for i in range(build.MAX_ACTIONS + 20)]
        ledger = build.build_ledger(None, NOW, {"a": lambda o, s: many})
        self.assertEqual(len(ledger.actions), build.MAX_ACTIONS)


class ResultTests(TestCase):
    def test_not_live_is_waiting_with_the_reason(self):
        result, why = build.result_for(action(1, 3, live=False, status="open"), NOW)
        self.assertEqual(result, Result.WAITING)
        self.assertIn("pull request is open", why)

    def test_live_inside_the_first_window_is_waiting(self):
        result, why = build.result_for(action(1, 3), NOW)
        self.assertEqual(result, Result.WAITING)
        self.assertIn("3 days ago", why)

    def test_after_the_first_window_it_is_unknown_not_a_guess(self):
        result, why = build.result_for(action(1, 20), NOW)
        self.assertEqual(result, Result.UNKNOWN)
        self.assertIn("not measured yet", why)


class SerializeTests(TestCase):
    def test_matches_the_frontend_shape_with_unknown_traffic(self):
        a = action(7, 20, evidence_url="https://www.runnersdigest.co.uk/post", live_detail="Verified")
        data = build.serialize(a, NOW)
        self.assertEqual(data["id"], "growth_task:7")
        self.assertEqual(data["placed_on"], "runnersdigest.co.uk")
        self.assertEqual([s["key"] for s in data["stages"]], ["live", "crawled", "indexed", "cited"])
        self.assertEqual(data["stages"][0]["detail"], "Verified")
        self.assertIsNone(data["stages"][1]["at"])
        self.assertTrue(all(v is None for v in data["traffic"].values()))
        self.assertTrue(data["at"].endswith("Z"))
        self.assertEqual(data["windows"], [])

    def test_no_placed_on_for_non_backlinks(self):
        a = action(1, 20, kind=Kind.SCHEMA_FIX, evidence_url="https://github.com/acme/site/pull/4")
        self.assertIsNone(build.serialize(a, NOW)["placed_on"])
