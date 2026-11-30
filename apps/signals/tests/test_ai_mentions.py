"""Signals > AI mentions: request building, parsing (real sandbox payloads), the
refresh with DataForSEO mocked (no network), spend guards and the API."""

import copy
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, Competitor
from apps.integrations.services.dataforseo import DataForSEOError
from apps.organizations.models import Organization
from apps.signals.management.commands import run_ai_mentions
from apps.signals.mentions import service
from apps.signals.mentions.calls import MULTI_TARGET_PATH, SEARCH_PATH, TARGET_PATH, build_calls
from apps.signals.mentions.market import MARKETS, domain_of, market_for
from apps.signals.mentions.parse import merge_totals, plain, questions_from, totals_from
from apps.signals.models import AiMentionQuestion, AiMentionSnapshot

FIXTURES = Path(__file__).parent / "fixtures"
CREDS = {"DATAFORSEO_LOGIN": "x", "DATAFORSEO_PASSWORD": "y", "AI_MENTIONS_DAILY_BUDGET_USD": 10}


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"llm_{name}.json").read_text(encoding="utf-8"))


def with_cost(body: dict, cost: float) -> dict:
    body = copy.deepcopy(body)
    body["tasks"][0]["cost"] = cost
    return body


class MarketTests(SimpleTestCase):
    def test_chosen_then_domain_then_currency_then_us(self):
        self.assertEqual(market_for(chosen="DE", url="https://b.co.uk").code, "DE")
        self.assertEqual(market_for(chosen="", url="https://www.b.co.uk/x").code, "GB")
        self.assertEqual(market_for(chosen="", url="https://b.com", currency="aud").code, "AU")
        self.assertEqual(market_for(chosen="ZZ", url="https://b.com").code, "US")

    def test_domain_is_bare(self):
        self.assertEqual(domain_of("https://WWW.Brand.co.uk/shop?x=1"), "brand.co.uk")
        self.assertEqual(domain_of("brand.com"), "brand.com")


class CallTests(SimpleTestCase):
    def test_us_brand_with_competitors_is_three_calls_covering_both_platforms(self):
        calls = build_calls("b.com", ["r1.com", "r2.com", "b.com", "r1.com"], MARKETS["US"])
        self.assertEqual([c.path for c in calls], [MULTI_TARGET_PATH, SEARCH_PATH, SEARCH_PATH])
        self.assertTrue(all("platform" not in c.body for c in calls))
        keys = [t["key"] for t in calls[0].body["targets"]]
        self.assertEqual(keys, ["b.com", "r1.com", "r2.com"])  # deduped, brand dropped from rivals
        gap = calls[2].body["target"]
        self.assertEqual(
            [(t["domain"], t["search_filter"]) for t in gap],
            [("r1.com", "include"), ("r2.com", "include"), ("b.com", "exclude")],
        )

    def test_non_us_brand_gets_chatgpt_in_the_us_and_google_in_its_market(self):
        calls = build_calls("b.co.uk", ["r.co.uk"], MARKETS["GB"])
        self.assertEqual(len(calls), 6)
        chat, google = calls[:3], calls[3:]
        self.assertTrue(
            all(c.body["platform"] == "chat_gpt" and c.body["location_code"] == 2840 for c in chat)
        )
        self.assertTrue(
            all(c.body["platform"] == "google" and c.body["location_code"] == 2826 for c in google)
        )

    def test_no_competitors_skips_the_gap_and_uses_single_target_totals(self):
        calls = build_calls("b.com", [], MARKETS["US"])
        self.assertEqual([c.path for c in calls], [TARGET_PATH, SEARCH_PATH])

    def test_competitors_are_capped_at_four(self):
        calls = build_calls("b.com", [f"r{i}.com" for i in range(9)], MARKETS["US"])
        self.assertEqual(len(calls[0].body["targets"]), 5)


class ParseTests(SimpleTestCase):
    def test_multi_target_totals_per_key_with_platforms(self):
        totals = totals_from(fixture("multi_target_metrics"), "bmw")
        self.assertEqual(totals["bmw"]["mentions"], 77321)
        self.assertIn("chat_gpt", totals["audi"]["platforms"])

    def test_single_target_totals_land_on_the_brand(self):
        totals = totals_from(fixture("target_metrics"), "b.com")
        self.assertEqual(list(totals), ["b.com"])
        self.assertGreater(totals["b.com"]["mentions"], 0)

    def test_two_platforms_merge(self):
        a = {"b.com": {"mentions": 3, "ai_search_volume": 10, "platforms": {"chat_gpt": {"mentions": 3}}}}
        b = {"b.com": {"mentions": 2, "ai_search_volume": 5, "platforms": {"google": {"mentions": 2}}}}
        merged = merge_totals(a, b)
        self.assertEqual(
            (merged["b.com"]["mentions"], sorted(merged["b.com"]["platforms"])), (5, ["chat_gpt", "google"])
        )
        self.assertEqual(a["b.com"]["mentions"], 3)  # input untouched

    def test_questions_read_sources_and_who_is_named(self):
        rows = questions_from(
            fixture("search_mentions"), brand="cars.com", competitors=["jalopnik.com", "nope.com"]
        )
        first, second = rows[0], rows[1]
        self.assertEqual((first["platform"], first["ai_search_volume"]), ("chat_gpt", 10712))
        self.assertEqual(first["competitors_named"], ["jalopnik.com"])  # www. subdomain counts
        self.assertTrue(second["brand_cited"])
        self.assertFalse(first["brand_cited"])
        self.assertLessEqual(len(first["answer_excerpt"]), 600)

    def test_answers_become_plain_text(self):
        self.assertEqual(plain("> **Best** [shoe](https://x.y) for a > b <b>", 80), "Best shoe for a > b <b>")
        self.assertEqual(len(plain("a" * 700, 600)), 600)


class _Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", owner_email="o@b.co", url="https://www.b.com")
        self.run = AnalysisRun.objects.create(
            url="https://b.com", organization=self.org, email="o@b.co", status="complete"
        )
        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://www.rival.com")

    def fake_post(self, failing=()):
        bodies = {
            MULTI_TARGET_PATH: with_cost(fixture("multi_target_metrics"), 0.1),
            TARGET_PATH: with_cost(fixture("target_metrics"), 0.1),
            SEARCH_PATH: with_cost(fixture("search_mentions"), 0.1),
        }

        def post(path, payload, **kwargs):
            assert kwargs == {"timeout": service.CALL_TIMEOUT_SECONDS, "max_retries": 0}
            purpose = (
                "gap"
                if any(t.get("search_filter") == "exclude" for t in payload[0].get("target", []))
                else path
            )
            if purpose in failing:
                raise DataForSEOError("boom")
            return bodies[path]

        return mock.patch.object(service, "post_live", side_effect=post)


@override_settings(**CREDS)
class RefreshTests(_Base):
    def test_a_refresh_stores_totals_questions_and_cost(self):
        with self.fake_post():
            snap = service.start_refresh(self.org, background=False)
        snap.refresh_from_db()
        self.assertEqual(
            (snap.status, snap.calls, snap.cost_usd, snap.market, snap.brand_domain),
            ("done", 3, Decimal("0.3000"), "US", "b.com"),
        )
        self.assertEqual(snap.error, "")
        kinds = sorted(set(AiMentionQuestion.objects.values_list("kind", flat=True)))
        self.assertEqual(kinds, ["brand", "gap"])

    def test_a_failing_call_keeps_the_rest_and_records_why(self):
        with self.fake_post(failing={"gap"}):
            snap = service.start_refresh(self.org, background=False)
        snap.refresh_from_db()
        self.assertEqual((snap.status, snap.calls), ("done", 2))
        self.assertIn("gap", snap.error)

    def test_all_calls_failing_marks_it_failed(self):
        with self.fake_post(failing={MULTI_TARGET_PATH, SEARCH_PATH, "gap"}):
            snap = service.start_refresh(self.org, background=False)
        snap.refresh_from_db()
        self.assertEqual((snap.status, snap.calls), ("failed", 0))

    @override_settings(AI_MENTIONS_DAILY_BUDGET_USD=0.15)
    def test_it_stops_when_the_budget_runs_out(self):
        with self.fake_post():
            snap = service.start_refresh(self.org, background=False)
        snap.refresh_from_db()
        self.assertEqual(snap.calls, 2)
        self.assertIn("budget", snap.error)


class GuardTests(_Base):
    @override_settings(DATAFORSEO_LOGIN="", DATAFORSEO_PASSWORD="")
    def test_not_configured(self):
        with self.assertRaises(service.RefreshRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "not_configured")

    @override_settings(**CREDS)
    def test_once_a_day_running_and_budget(self):
        snap = AiMentionSnapshot.objects.create(organization=self.org, status="running")
        with self.assertRaises(service.RefreshRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "running")
        AiMentionSnapshot.objects.filter(pk=snap.pk).update(status="done", calls=3)
        with self.assertRaises(service.RefreshRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "too_soon")
        AiMentionSnapshot.objects.filter(pk=snap.pk).update(created_at=timezone.now() - timedelta(days=2))
        other = Organization.objects.create(name="O", owner_email="x@o.co", url="https://o.com")
        AiMentionSnapshot.objects.create(organization=other, status="done", cost_usd=Decimal("10"))
        with self.assertRaises(service.RefreshRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "budget")

    @override_settings(**CREDS)
    def test_a_failed_attempt_with_no_calls_does_not_block(self):
        AiMentionSnapshot.objects.create(organization=self.org, status="failed", calls=0)
        service.check_can_start(self.org)  # no exception


@override_settings(**CREDS)
class WeeklyTests(_Base):
    def test_due_brands_skip_recent_ones_and_old_questions_are_pruned(self):
        self.assertEqual(list(run_ai_mentions.due_orgs()), [self.org])
        old = AiMentionSnapshot.objects.create(organization=self.org, status="done", calls=3)
        AiMentionQuestion.objects.create(snapshot=old, kind="brand", platform="chat_gpt", question="q")
        self.assertEqual(list(run_ai_mentions.due_orgs()), [])
        AiMentionSnapshot.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(weeks=13))
        self.assertEqual(run_ai_mentions.prune(), 1)
        self.assertTrue(AiMentionSnapshot.objects.filter(pk=old.pk).exists())  # totals kept for the trend


@override_settings(REQUIRE_VERIFIED_IDENTITY=False, **CREDS)
class ApiTests(_Base):
    def call(self, method, path, email="o@b.co", **kw):
        with mock.patch("core.auth.identity.verified_email", return_value=email):
            return getattr(self.client, method)(f"/api/signals/runs/s/{self.run.slug}/{path}", **kw)

    def test_empty_state_then_latest_with_share_and_questions(self):
        body = self.call("get", "ai-mentions/").json()
        self.assertEqual((body["configured"], body["latest"], body["market"]["code"]), (True, None, "US"))
        with self.fake_post():
            service.start_refresh(self.org, background=False)
        latest = self.call("get", "ai-mentions/").json()["latest"]
        self.assertTrue(latest["brand_questions"] and latest["gap_questions"])
        self.assertEqual(len(self.call("get", "ai-mentions/").json()["trend"]), 1)

    def test_refresh_is_202_then_429_and_out_of_scope_is_404(self):
        with mock.patch.object(service, "run_in_background_with_status"):
            self.assertEqual(self.call("post", "ai-mentions/refresh/").status_code, 202)
        AiMentionSnapshot.objects.update(status="done", calls=3)
        res = self.call("post", "ai-mentions/refresh/")
        self.assertEqual((res.status_code, res.json()["code"]), (429, "too_soon"))
        self.assertEqual(self.call("get", "ai-mentions/", email="x@evil.com").status_code, 404)
        self.assertEqual(self.call("post", "ai-mentions/refresh/", email="x@evil.com").status_code, 404)

    def test_market_can_be_set_and_reset(self):
        res = self.call(
            "patch", "ai-mentions/market/", data={"market": "gb"}, content_type="application/json"
        )
        self.assertEqual(res.json()["market"]["code"], "GB")
        self.assertEqual(
            self.call(
                "patch", "ai-mentions/market/", data={"market": "ZZ"}, content_type="application/json"
            ).status_code,
            400,
        )
        res = self.call("patch", "ai-mentions/market/", data={"market": ""}, content_type="application/json")
        self.assertEqual(res.json()["market"]["code"], "US")
