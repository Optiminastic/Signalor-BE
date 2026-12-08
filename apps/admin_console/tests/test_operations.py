"""Phase 3: system health, provider balances, growth agent and referrals/partners."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

import requests
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.admin_console.services import providers
from apps.admin_console.services.tokens import issue_token
from apps.analyzer.models import AnalysisRun
from apps.growth_agent.models import GrowthProgram
from apps.organizations.models import Organization
from apps.partners.models import Partner, PartnerCommission
from apps.referrals.models import Referral

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "ops-tests"}}


class _Base(TestCase):
    def setUp(self):
        staff = User.objects.create_user(
            username="staff", email="staff@optiminastic.com", password="x" * 12, is_staff=True
        )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")
        self.org = Organization.objects.create(
            name="Acme", url="https://acme.com", slug="acme", owner_email="o@acme.com"
        )


@override_settings(CACHES=LOCMEM)
class HealthTests(_Base):
    def test_reports_services_and_stuck_and_failed_runs(self):
        cache.clear()
        stuck = AnalysisRun.objects.create(
            organization=self.org,
            url="https://acme.com",
            email="o@acme.com",
            status="crawling",
            storefront_password="secret-pw",
        )
        AnalysisRun.objects.filter(pk=stuck.pk).update(created_at=timezone.now() - timedelta(hours=3))
        AnalysisRun.objects.create(
            url="https://b.com", email="b@b.com", status="failed", error_message="boom " * 200
        )
        res = self.client.get(reverse("admin_console:health"))
        self.assertEqual(res.status_code, 200)
        data = res.json()
        keys = [s["key"] for s in data["services"]]
        self.assertEqual(
            keys,
            ["database", "cache", "analysis_worker", "drip_scheduler", "growth_scheduler", "console_metrics"],
        )
        self.assertEqual(len(data["pipeline"]["stuck"]), 1)
        self.assertEqual(data["pipeline"]["recent_failures"][0]["error"][:4], "boom")
        self.assertLessEqual(len(data["pipeline"]["recent_failures"][0]["error"]), 300)
        self.assertNotIn("secret-pw", res.content.decode())
        self.assertEqual(data["pipeline"]["failure_rate_24h"], 100.0)

    def test_stale_heartbeat_is_down(self):
        cache.clear()
        from apps.drip.scheduler import HEARTBEAT_CACHE_KEY

        cache.set(HEARTBEAT_CACHE_KEY, (timezone.now() - timedelta(hours=2)).isoformat(), 600)
        drip = next(
            s
            for s in self.client.get(reverse("admin_console:health")).json()["services"]
            if s["key"] == "drip_scheduler"
        )
        self.assertEqual(drip["status"], "down")
        self.assertEqual(self.client.get(reverse("admin_console:health")).json()["overall"], "down")


def _reply(payload, status=200):
    r = requests.Response()
    r.status_code = status
    r._content = __import__("json").dumps(payload).encode()
    return r


@override_settings(
    CACHES=LOCMEM,
    DATAFORSEO_LOGIN="l",
    DATAFORSEO_PASSWORD="p",
    HUNTER_API_KEY="hk",
    SCRAPER_API_KEY="sk",
    SCRAPER_API_PROVIDER="scrapingbee",
    APOLLO_API_KEY="",
    RESEND_API_KEY="rk",
)
class ProviderTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_parsers(self):
        b = providers.parse_openrouter({"data": {"total_credits": 100, "total_usage": 95}})
        self.assertEqual((b.remaining, b.status), (5.0, "down"))
        b = providers.parse_dataforseo({"tasks": [{"result": [{"money": {"balance": 20.5}}]}]})
        self.assertEqual((b.remaining, b.status), (20.5, "warn"))
        b = providers.parse_dataforseo({"tasks": [{"result": [{"money": {"balance": -0.003}}]}]})
        self.assertEqual(b.summary, "$0.00 balance")
        b = providers.parse_hunter({"data": {"requests": {"searches": {"used": 10, "available": 500}}}})
        self.assertEqual((b.remaining, b.status), (490.0, "ok"))
        b = providers.parse_scrapingbee({"max_api_credit": 1000, "used_api_credit": 950})
        self.assertEqual((b.remaining, b.status), (50.0, "warn"))

    @mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "or-secret"})
    def test_balances_never_leak_keys_and_survive_failures(self):
        def fake_get(url, **kw):
            if "openrouter" in url:
                return _reply({"data": {"total_credits": 200, "total_usage": 20}})
            if "dataforseo" in url:
                return _reply({}, status=401)
            if "hunter" in url:
                raise requests.ConnectionError("down")
            return _reply({"max_api_credit": 100, "used_api_credit": 0})

        data = providers.balances(refresh=True, http=fake_get)
        by_key = {p["key"]: p for p in data["providers"]}
        self.assertEqual(by_key["openrouter"]["status"], "ok")
        self.assertEqual(by_key["dataforseo"]["status"], "unknown")
        self.assertIn("401", by_key["dataforseo"]["detail"])
        self.assertEqual(by_key["hunter"]["status"], "unknown")
        self.assertEqual(by_key["apollo"]["status"], "unconfigured")
        self.assertEqual(by_key["resend"]["status"], "unknown")
        text = str(data)
        for secret in ("or-secret", "hk", "sk'", "rk'"):
            self.assertNotIn(secret, text)

    @mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": ""})
    def test_cached_until_refresh(self):
        calls = []

        def fake_get(url, **kw):
            calls.append(url)
            return _reply({})

        providers.balances(refresh=True, http=fake_get)
        first = len(calls)
        providers.balances(http=fake_get)
        self.assertEqual(len(calls), first)
        providers.balances(refresh=True, http=fake_get)
        self.assertEqual(len(calls), first * 2)


class GrowthTests(_Base):
    def test_stale_running_program_is_flagged_first(self):
        GrowthProgram.objects.create(organization=self.org, status="active", created_by_email="o@acme.com")
        other = Organization.objects.create(name="B", url="https://b.com", slug="b", owner_email="b@b.com")
        GrowthProgram.objects.create(organization=other, status="paused", created_by_email="b@b.com")
        data = self.client.get(reverse("admin_console:growth")).json()
        self.assertEqual(data["programs"]["total"], 2)
        self.assertEqual(data["programs"]["stale"], 1)
        self.assertEqual(data["rows"][0]["slug"], "acme")
        self.assertTrue(data["rows"][0]["stale"])
        self.assertFalse(data["rows"][1]["stale"])  # paused programs are not expected to tick


class ReferralsTests(_Base):
    def test_summary_and_partner_owed_without_payout_details(self):
        Referral.objects.create(
            referrer_email="a@a.com", referee_email="b@b.com", code_used="X1", status="paid"
        )
        Referral.objects.create(
            referrer_email="a@a.com", referee_email="c@c.com", code_used="X1", status="pending"
        )
        partner = Partner.objects.create(email="p@p.com", code="PCODE", payout_details="IBAN GB00 SECRET")
        PartnerCommission.objects.create(
            partner=partner,
            referee_email="b@b.com",
            payment_id="pay_1",
            gross_amount=Decimal("100"),
            post_discount_amount=Decimal("100"),
            commission_percent_snapshot=20,
            commission_amount=Decimal("20"),
            currency="USD",
        )
        res = self.client.get(reverse("admin_console:referrals"))
        data = res.json()
        self.assertEqual(data["referrals"]["referrals"]["conversion_pct"], 50.0)
        self.assertEqual(data["partners"]["owed"], [{"currency": "USD", "amount": 20.0}])
        self.assertEqual(data["partners"]["rows"][0]["owed"], [{"currency": "USD", "amount": 20.0}])
        self.assertNotIn("SECRET", res.content.decode())
