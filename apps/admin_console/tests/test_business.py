"""Phase 2: costs & margins, revenue, funnel and the nightly metrics job."""

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import InvoiceRecord, Subscription, User
from apps.admin_console.models import DailyMetric
from apps.admin_console.selectors import metrics, money
from apps.admin_console.services.tokens import issue_token
from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization
from apps.signals.models import ReviewRefresh

CUSTOMER = "owner@acme.com"
FX = {"gbp": 1.0, "usd": 0.5}


def _invoice(email, amount, currency="gbp", when=None, plan="starter", pid=None):
    inv = InvoiceRecord.objects.create(
        email=email,
        payment_id=pid or f"pay_{email}_{amount}_{currency}",
        amount=Decimal(amount),
        currency=currency,
        plan=plan,
    )
    if when is not None:
        InvoiceRecord.objects.filter(pk=inv.pk).update(created_at=when)
    return inv


@override_settings(ADMIN_CONSOLE_FX_TO_GBP=FX)
class _Base(TestCase):
    def setUp(self):
        staff = User.objects.create_user(
            username="staff", email="staff@optiminastic.com", password="x" * 12, is_staff=True
        )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")
        Subscription.objects.create(email=CUSTOMER, plan="starter", status="active")
        self.org = Organization.objects.create(
            name="Acme", url="https://acme.com", slug="acme", owner_email=CUSTOMER
        )
        AnalysisRun.objects.create(
            organization=self.org,
            url="https://acme.com",
            email=CUSTOMER,
            status="complete",
            llm_cost_usd=10.0,
        )


class CostsTests(_Base):
    def test_margin_uses_collected_revenue_and_converted_cost(self):
        _invoice(CUSTOMER, "40.00")
        ReviewRefresh.objects.create(organization=self.org, cost_usd=Decimal("2.0"))
        res = self.client.get(reverse("admin_console:costs"))
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["totals"]["cost_usd"], 12.0)
        self.assertEqual(data["totals"]["cost_gbp"], 6.0)  # at the configured 0.5 rate
        self.assertEqual(data["totals"]["revenue_gbp"], 40.0)
        self.assertEqual(data["totals"]["margin_gbp"], 34.0)
        self.assertEqual(data["totals"]["outside_budget_usd"], 2.0)
        row = data["accounts"][0]
        self.assertEqual((row["email"], row["margin_gbp"], row["margin_pct"]), (CUSTOMER, 34.0, 85.0))
        self.assertEqual(len(data["series"]), 30)

    def test_payment_in_unknown_currency_is_counted_not_converted(self):
        _invoice(CUSTOMER, "1000", currency="jpy")
        data = self.client.get(reverse("admin_console:costs")).json()
        self.assertEqual(data["totals"]["revenue_gbp"], 0.0)
        self.assertEqual(data["totals"]["unconverted_payments"], 1)

    def test_internal_accounts_are_excluded_from_the_margin_table(self):
        AnalysisRun.objects.create(
            url="https://x.com", email="dev@optiminastic.com", status="complete", llm_cost_usd=3.0
        )
        data = self.client.get(reverse("admin_console:costs")).json()
        self.assertNotIn("dev@optiminastic.com", [r["email"] for r in data["accounts"]])
        self.assertEqual(data["totals"]["internal_cost_usd"], 3.0)

    def test_window_is_validated(self):
        self.assertEqual(self.client.get(reverse("admin_console:costs"), {"days": "5"}).status_code, 400)
        self.assertEqual(self.client.get(reverse("admin_console:costs"), {"days": "x"}).status_code, 400)
        self.assertEqual(self.client.get(reverse("admin_console:costs"), {"days": "90"}).status_code, 200)


class RevenueTests(_Base):
    def test_months_cover_the_current_month_and_sum_payments(self):
        _invoice(CUSTOMER, "79.99")
        _invoice(CUSTOMER, "10.00", currency="usd")
        _invoice("old@acme.com", "50.00", when=timezone.now() - timedelta(days=500))
        data = self.client.get(reverse("admin_console:revenue"), {"months": 6}).json()
        self.assertEqual(len(data["months"]), 6)
        current = data["months"][-1]
        self.assertEqual(current["month"], timezone.now().strftime("%Y-%m"))
        self.assertEqual(current["revenue_gbp"], 84.99)
        self.assertEqual(current["payments"], 2)
        self.assertEqual(data["active"]["count"], 1)

    def test_payment_problems_list_only_real_subscriptions(self):
        Subscription.objects.create(
            email="late@acme.com", plan="starter", status="past_due", payment_subscription_id="sub_1"
        )
        Subscription.objects.create(
            email="never@acme.com", plan="starter", status="unpaid"
        )  # abandoned checkout
        emails = [
            p["email"] for p in self.client.get(reverse("admin_console:revenue")).json()["payment_problems"]
        ]
        self.assertEqual(emails, ["late@acme.com"])


class FunnelTests(_Base):
    def test_steps_are_monotonic_and_counted(self):
        Subscription.objects.create(email="browser@acme.com", plan="starter", status="unpaid")
        data = self.client.get(reverse("admin_console:funnel")).json()
        counts = {s["key"]: s["count"] for s in data["steps"]}
        self.assertEqual(counts["signed_up"], 2)
        self.assertEqual(counts["brand"], 1)
        self.assertEqual(counts["analysis_complete"], 1)
        self.assertEqual(counts["paid"], 1)
        self.assertEqual(len(data["weeks"]), 8)


@override_settings(ADMIN_CONSOLE_FX_TO_GBP=FX)
class NightlyMetricsTests(TestCase):
    def setUp(self):
        self.yesterday = timezone.now().date() - timedelta(days=1)

    def _at(self, day, hour=12):
        return datetime.combine(day, time.min, tzinfo=UTC) + timedelta(hours=hour)

    def test_command_records_yesterday_with_point_in_time_values(self):
        Subscription.objects.create(email=CUSTOMER, plan="starter", status="active")
        run = AnalysisRun.objects.create(
            url="https://acme.com", email=CUSTOMER, status="failed", llm_cost_usd=4.0
        )
        AnalysisRun.objects.filter(pk=run.pk).update(created_at=self._at(self.yesterday))
        _invoice(CUSTOMER, "20.00", when=self._at(self.yesterday))
        call_command("snapshot_console_metrics", stdout=StringIO())
        row = DailyMetric.objects.get(date=self.yesterday)
        self.assertEqual(
            (row.analyses, row.analyses_failed, row.llm_cost_usd, row.revenue_gbp), (1, 1, 4.0, 20.0)
        )
        self.assertEqual(row.paying_customers, 1)
        self.assertEqual(row.estimated_mrr_gbp, 79.99)

    def test_rerun_is_idempotent_and_backfill_leaves_point_in_time_empty(self):
        out = StringIO()
        call_command("snapshot_console_metrics", "--backfill", "3", stdout=out)
        call_command("snapshot_console_metrics", "--backfill", "3", stdout=out)
        self.assertEqual(DailyMetric.objects.count(), 4)
        older = DailyMetric.objects.get(date=self.yesterday - timedelta(days=2))
        self.assertIsNone(older.paying_customers)
        self.assertIsNotNone(DailyMetric.objects.get(date=self.yesterday).paying_customers)

    def test_unfinished_days_and_bad_input_are_refused(self):
        with self.assertRaises(CommandError):
            call_command(
                "snapshot_console_metrics", "--date", timezone.now().date().isoformat(), stdout=StringIO()
            )
        with self.assertRaises(CommandError):
            call_command("snapshot_console_metrics", "--date", "yesterday", stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("snapshot_console_metrics", "--backfill", "9999", stdout=StringIO())

    def test_daily_endpoint_returns_rows_in_date_order(self):
        metrics.snapshot(self.yesterday - timedelta(days=1), with_point_in_time=False)
        metrics.snapshot(self.yesterday, with_point_in_time=True)
        staff = User.objects.create_user(
            username="s", email="s@optiminastic.com", password="x" * 12, is_staff=True
        )
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")
        data = client.get(reverse("admin_console:metrics-daily"), {"days": 30}).json()
        self.assertEqual(
            [r["date"] for r in data["rows"]],
            [(self.yesterday - timedelta(days=1)).isoformat(), self.yesterday.isoformat()],
        )


class FxTests(TestCase):
    def test_to_gbp(self):
        rates = {"gbp": 1.0, "usd": 0.8}
        self.assertEqual(money.to_gbp(Decimal("10"), "USD", rates), 8.0)
        self.assertIsNone(money.to_gbp(Decimal("10"), "jpy", rates))
        self.assertIsNone(money.to_gbp(None, "gbp", rates))
