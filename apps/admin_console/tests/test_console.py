"""Admin console API: authentication, authorization, data and the audit trail."""

from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import PLAN_LIMITS, AccountProfile, Subscription, UsageLimitOverride, User
from apps.admin_console.models import AdminAuditLog, AuditRecordImmutableError
from apps.admin_console.selectors.users import resolve_ai_budget
from apps.admin_console.services.tokens import issue_token
from apps.admin_console.throttling import AdminLoginThrottle
from apps.analyzer.models import AnalysisRun
from apps.analyzer.services.llm_spend import limit_for
from apps.organizations.models import Organization

CUSTOMER = "owner@acme.com"
PASSWORD = "correct-horse-battery"
LOCMEM = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "admin-console-tests"}
}


def _staff(username="staff", email="staff@optiminastic.com", **extra):
    return User.objects.create_user(username=username, email=email, password=PASSWORD, is_staff=True, **extra)


class _ConsoleTestCase(TestCase):
    def setUp(self):
        self.staff = _staff()
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(self.staff)}")
        Subscription.objects.create(email=CUSTOMER, plan="starter", status="active")
        self.org = Organization.objects.create(
            name="Acme", url="https://acme.com", slug="acme", owner_email=CUSTOMER
        )
        AnalysisRun.objects.create(
            organization=self.org, url="https://acme.com", email=CUSTOMER, status="complete", llm_cost_usd=5.0
        )


class LoginTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.url = reverse("admin_console:login")

    def test_staff_can_log_in_with_username_or_email(self):
        _staff()
        for identifier in ("staff", "staff@optiminastic.com", "STAFF@optiminastic.com"):
            res = self.client.post(self.url, {"identifier": identifier, "password": PASSWORD}, format="json")
            self.assertEqual(res.status_code, 200, identifier)
            self.assertTrue(res.json()["token"])
        self.assertEqual(AdminAuditLog.objects.filter(action="login").count(), 3)

    def test_wrong_password_is_401_and_audited(self):
        _staff()
        res = self.client.post(self.url, {"identifier": "staff", "password": "nope"}, format="json")
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.json()["code"], "invalid_credentials")
        self.assertTrue(AdminAuditLog.objects.filter(action="login_failed").exists())

    def test_non_staff_user_cannot_log_in(self):
        User.objects.create_user(username="cust", email=CUSTOMER, password=PASSWORD)
        res = self.client.post(self.url, {"identifier": CUSTOMER, "password": PASSWORD}, format="json")
        self.assertEqual(res.status_code, 401)

    def test_inactive_staff_cannot_log_in(self):
        _staff(is_active=False)
        res = self.client.post(self.url, {"identifier": "staff", "password": PASSWORD}, format="json")
        self.assertEqual(res.status_code, 401)

    @override_settings(CACHES=LOCMEM)
    @mock.patch.object(AdminLoginThrottle, "THROTTLE_RATES", {"admin_login": "10/minute"})
    def test_login_is_rate_limited_per_ip(self):
        # Development/test settings disable throttles; pin the production rate here.
        cache.clear()
        codes = [
            self.client.post(self.url, {"identifier": "x", "password": "y"}, format="json").status_code
            for _ in range(12)
        ]
        self.assertIn(429, codes)


class TokenTests(TestCase):
    def setUp(self):
        self.staff = _staff()
        self.client = APIClient()
        self.me = reverse("admin_console:me")

    def _get(self, token):
        return self.client.get(self.me, HTTP_AUTHORIZATION=f"AdminToken {token}")

    def test_valid_token(self):
        self.assertEqual(self._get(issue_token(self.staff)).status_code, 200)

    def test_missing_or_garbage_token_is_401(self):
        self.assertEqual(self.client.get(self.me).status_code, 401)
        self.assertEqual(self._get("garbage").status_code, 401)

    def test_bearer_scheme_is_not_accepted(self):
        res = self.client.get(self.me, HTTP_AUTHORIZATION=f"Bearer {issue_token(self.staff)}")
        self.assertEqual(res.status_code, 401)

    def test_password_change_revokes_token(self):
        token = issue_token(self.staff)
        self.staff.set_password("a-new-password-123")
        self.staff.save()
        self.assertEqual(self._get(token).status_code, 401)

    def test_removing_staff_revokes_token(self):
        token = issue_token(self.staff)
        User.objects.filter(pk=self.staff.pk).update(is_staff=False)
        self.assertEqual(self._get(token).status_code, 401)

    @override_settings(ADMIN_CONSOLE_TOKEN_TTL_SECONDS=60)
    def test_expired_token_is_401(self):
        token = issue_token(self.staff)
        later = timezone.now() + timedelta(minutes=5)
        with mock.patch("django.core.signing.time.time", return_value=later.timestamp()):
            self.assertEqual(self._get(token).status_code, 401)

    def test_token_for_non_staff_user_is_rejected(self):
        customer = User.objects.create_user(username="cust", email=CUSTOMER, password=PASSWORD)
        self.assertEqual(self._get(issue_token(customer)).status_code, 401)


class EveryEndpointRequiresStaffTests(TestCase):
    """No console endpoint may answer without a valid staff token."""

    ROUTES = [
        ("get", "admin_console:me", {}),
        ("get", "admin_console:overview", {}),
        ("get", "admin_console:users", {}),
        ("get", "admin_console:user", {"email": CUSTOMER}),
        ("get", "admin_console:user-usage", {"email": CUSTOMER}),
        ("post", "admin_console:user-phone", {"email": CUSTOMER}),
        ("get", "admin_console:user-credit-history", {"email": CUSTOMER}),
        ("post", "admin_console:user-overrides", {"email": CUSTOMER}),
        ("delete", "admin_console:user-override", {"email": CUSTOMER, "limit_key": "max_prompts"}),
        ("get", "admin_console:brands", {}),
        ("get", "admin_console:audit-log", {}),
        ("get", "admin_console:costs", {}),
        ("get", "admin_console:revenue", {}),
        ("get", "admin_console:funnel", {}),
        ("get", "admin_console:metrics-daily", {}),
        ("get", "admin_console:health", {}),
        ("get", "admin_console:providers", {}),
        ("get", "admin_console:growth", {}),
        ("get", "admin_console:referrals", {}),
        ("get", "admin_console:alerts", {}),
        ("post", "admin_console:alerts-check", {}),
        ("post", "admin_console:alert-acknowledge", {"alert_id": 1}),
        ("get", "admin_console:blocks", {}),
        ("post", "admin_console:run-stop", {"slug": "abc"}),
        ("post", "admin_console:kill-switch", {"slug": "acme"}),
        ("post", "admin_console:kill-switch-release", {"slug": "acme"}),
        ("post", "admin_console:run-retry", {"slug": "abc"}),
        ("post", "admin_console:partner-payout", {"code": "abc"}),
        ("get", "admin_console:drip", {}),
        ("get", "admin_console:export", {"dataset": "users"}),
        ("get", "admin_console:user-notes", {"email": "a@b.com"}),
        ("post", "admin_console:user-notes", {"email": "a@b.com"}),
    ]

    def test_anonymous_gets_401(self):
        client = APIClient()
        for method, name, kwargs in self.ROUTES:
            res = getattr(client, method)(reverse(name, kwargs=kwargs))
            self.assertEqual(res.status_code, 401, name)

    def test_customer_session_cannot_reach_console(self):
        customer = User.objects.create_user(username="cust", email=CUSTOMER, password=PASSWORD)
        client = APIClient()
        client.force_login(customer)  # a Django session cookie is not a console credential
        for method, name, kwargs in self.ROUTES:
            res = getattr(client, method)(reverse(name, kwargs=kwargs))
            self.assertEqual(res.status_code, 401, name)


class UserListTests(_ConsoleTestCase):
    def test_lists_customers_with_plan_and_usage(self):
        res = self.client.get(reverse("admin_console:users"))
        self.assertEqual(res.status_code, 200)
        rows = {r["email"]: r for r in res.json()["results"]}
        row = rows[CUSTOMER]
        self.assertEqual(row["plan"], "starter")
        self.assertEqual(row["brands"], 1)
        self.assertEqual(row["analyses_30d"], 1)
        self.assertEqual(row["llm_spend_30d"], 5.0)
        self.assertEqual(row["ai_budget_pct"], 20.0)  # $5 of $25

    def test_staff_accounts_are_not_listed_as_customers(self):
        res = self.client.get(reverse("admin_console:users"))
        self.assertNotIn(self.staff.email, [r["email"] for r in res.json()["results"]])

    def test_search_and_filters(self):
        AccountProfile.objects.create(email="agency@studio.io", account_type="agency", agency_name="Studio")
        res = self.client.get(reverse("admin_console:users"), {"q": "studio"})
        self.assertEqual([r["email"] for r in res.json()["results"]], ["agency@studio.io"])
        res = self.client.get(reverse("admin_console:users"), {"plan": "none"})
        self.assertNotIn(CUSTOMER, [r["email"] for r in res.json()["results"]])
        res = self.client.get(reverse("admin_console:users"), {"account_type": "agency"})
        self.assertEqual(res.json()["count"], 1)

    def test_page_size_is_capped(self):
        res = self.client.get(reverse("admin_console:users"), {"page_size": 10_000})
        self.assertEqual(res.json()["page_size"], 100)


class UserDetailTests(_ConsoleTestCase):
    def test_detail_is_returned_and_audited(self):
        res = self.client.get(reverse("admin_console:user", kwargs={"email": CUSTOMER}))
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["subscription"]["plan"], "starter")
        self.assertEqual(body["brands"][0]["slug"], "acme")
        self.assertTrue(any(e["kind"] == "analysis" for e in body["timeline"]))
        self.assertTrue(AdminAuditLog.objects.filter(action="view_user", target=CUSTOMER).exists())

    def test_unknown_email_is_404(self):
        res = self.client.get(reverse("admin_console:user", kwargs={"email": "ghost@nowhere.com"}))
        self.assertEqual(res.status_code, 404)

    def test_invalid_email_is_400(self):
        res = self.client.get(reverse("admin_console:user", kwargs={"email": "not-an-email"}))
        self.assertEqual(res.status_code, 400)

    def test_response_never_contains_secrets(self):
        res = self.client.get(reverse("admin_console:user", kwargs={"email": CUSTOMER}))
        text = res.content.decode()
        for forbidden in (
            "access_token",
            "refresh_token",
            "payment_customer_id",
            "password",
            "storefront_password",
        ):
            self.assertNotIn(forbidden, text)


class UsageTests(_ConsoleTestCase):
    def _meters(self):
        res = self.client.get(reverse("admin_console:user-usage", kwargs={"email": CUSTOMER}))
        self.assertEqual(res.status_code, 200)
        return res.json()

    def test_meters_match_plan(self):
        body = self._meters()
        by_key = {(m["key"], m["brand"]): m for m in body["meters"]}
        self.assertEqual(by_key[("max_brands", "")]["used"], 1)
        self.assertEqual(by_key[("max_brands", "")]["limit"], 1)
        self.assertEqual(by_key[("max_llm_spend_usd", "")]["used"], 5.0)
        self.assertEqual(by_key[("max_llm_spend_usd", "")]["limit"], 25.0)
        analyses = by_key[("max_analyses_per_month", "Acme")]
        self.assertEqual(analyses["used"], 1)
        self.assertEqual(analyses["limit"], PLAN_LIMITS["starter"]["max_analyses_per_month"])

    def test_credit_history_newest_first(self):
        AnalysisRun.objects.create(
            organization=self.org, url="https://acme.com", email=CUSTOMER, llm_cost_usd=1.0
        )
        res = self.client.get(reverse("admin_console:user-credit-history", kwargs={"email": CUSTOMER}))
        events = res.json()["results"]
        self.assertGreaterEqual(len(events), 2)
        times = [e["at"] for e in events]
        self.assertEqual(times, sorted(times, reverse=True))


class OverrideTests(_ConsoleTestCase):
    def _url(self, email=CUSTOMER):
        return reverse("admin_console:user-overrides", kwargs={"email": email})

    def test_set_override_changes_meter_and_enforcement_and_is_audited(self):
        res = self.client.post(
            self._url(),
            {"limit_key": "max_llm_spend_usd", "value": 100, "reason": "Pilot customer"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        meter = next(m for m in res.json()["meters"] if m["key"] == "max_llm_spend_usd")
        self.assertEqual(meter["limit"], 100.0)
        self.assertEqual(meter["plan_limit"], 25.0)
        self.assertEqual(meter["override"]["reason"], "Pilot customer")
        self.assertEqual(limit_for(CUSTOMER), 100.0)  # the product's own gate sees it
        log = AdminAuditLog.objects.get(action="override_set")
        self.assertEqual(log.target, CUSTOMER)
        self.assertEqual(log.detail["after"]["value"], 100.0)
        self.assertIsNone(log.detail["before"])

    def test_replacing_override_records_before(self):
        for value in (50, 75):
            self.client.post(
                self._url(), {"limit_key": "max_prompts", "value": value, "reason": "upgrade"}, format="json"
            )
        self.assertEqual(UsageLimitOverride.objects.get(email=CUSTOMER, limit_key="max_prompts").value, 75)
        latest = AdminAuditLog.objects.filter(action="override_set").first()
        self.assertEqual(latest.detail["before"]["value"], 50)

    def test_remove_override(self):
        self.client.post(
            self._url(), {"limit_key": "max_prompts", "value": 50, "reason": "upgrade"}, format="json"
        )
        url = reverse("admin_console:user-override", kwargs={"email": CUSTOMER, "limit_key": "max_prompts"})
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertFalse(UsageLimitOverride.objects.exists())
        self.assertTrue(AdminAuditLog.objects.filter(action="override_removed").exists())
        self.assertEqual(self.client.delete(url).status_code, 404)

    def test_validation(self):
        cases = [
            {"limit_key": "max_prompts", "value": 0, "reason": "zero prompts"},  # prompts need >= 1
            {"limit_key": "max_prompts", "value": 2.5, "reason": "fraction"},
            {"limit_key": "max_llm_spend_usd", "value": 999999, "reason": "typo"},
            {"limit_key": "max_prompts", "value": -1, "reason": "negative"},
            {"limit_key": "max_prompts", "value": 20, "reason": ""},
            {"limit_key": "bogus", "value": 1, "reason": "unknown key"},
            {
                "limit_key": "max_prompts",
                "value": 20,
                "reason": "past",
                "expires_at": (timezone.now() - timedelta(days=1)).isoformat(),
            },
        ]
        for body in cases:
            res = self.client.post(self._url(), body, format="json")
            self.assertEqual(res.status_code, 400, body)
        self.assertFalse(UsageLimitOverride.objects.exists())

    def test_unknown_account_is_404(self):
        res = self.client.post(
            self._url("ghost@nowhere.com"),
            {"limit_key": "max_prompts", "value": 20, "reason": "x y z"},
            format="json",
        )
        self.assertEqual(res.status_code, 404)

    def test_internal_account_rejected(self):
        Subscription.objects.create(email="dev@optiminastic.com", plan="business", status="active")
        res = self.client.post(
            self._url("dev@optiminastic.com"),
            {"limit_key": "max_prompts", "value": 20, "reason": "nope"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)


class AuditLogTests(_ConsoleTestCase):
    def test_rows_are_append_only(self):
        row = AdminAuditLog.objects.create(actor_email="a@b.com", action="login")
        with self.assertRaises(AuditRecordImmutableError):
            row.save()
        with self.assertRaises(AuditRecordImmutableError):
            row.delete()
        with self.assertRaises(AuditRecordImmutableError):
            AdminAuditLog.objects.all().delete()
        with self.assertRaises(AuditRecordImmutableError):
            AdminAuditLog.objects.update(action="x")

    def test_audit_log_endpoint_is_read_only(self):
        url = reverse("admin_console:audit-log")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {}).status_code, 405)
        self.assertEqual(self.client.delete(url).status_code, 405)


class OverviewAndBrandsTests(_ConsoleTestCase):
    def test_overview(self):
        res = self.client.get(reverse("admin_console:overview"))
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["revenue"]["paying_customers"], 1)
        self.assertEqual(body["revenue"]["estimated_mrr_gbp"], PLAN_LIMITS["starter"]["price_gbp"])
        self.assertEqual(len(body["series"]["llm_spend_30d"]), 30)
        self.assertFalse(body["directory_connected"])

    def test_brands(self):
        res = self.client.get(reverse("admin_console:brands"), {"q": "acme"})
        self.assertEqual(res.status_code, 200)
        row = res.json()["results"][0]
        self.assertEqual(row["owner_email"], CUSTOMER)
        self.assertEqual(row["runs_30d"], 1)
        self.assertEqual(row["latest_run"]["status"], "complete")


class BudgetParityTests(TestCase):
    """The roster's bulk budget must equal the product's own limit_for()."""

    def test_parity_across_plans_and_overrides(self):
        cases = [
            ("a@x.com", "starter", "active", None),
            ("b@x.com", "pro", "active", None),
            ("c@x.com", "business", "active", None),
            ("d@x.com", "pro", "canceled", None),
            ("e@x.com", "starter", "active", 80.0),
        ]
        for email, plan, status, override in cases:
            Subscription.objects.create(email=email, plan=plan, status=status)
            overrides = {}
            if override is not None:
                UsageLimitOverride.objects.create(
                    email=email,
                    limit_key="max_llm_spend_usd",
                    value=override,
                    reason="t",
                    created_by_email="s@x.com",
                )
                overrides = {"max_llm_spend_usd": override}
            effective = plan if status == "active" else "starter"
            expected = limit_for(email)
            got = resolve_ai_budget(effective, False, overrides)
            self.assertEqual(got, expected if expected > 0 else None, email)
