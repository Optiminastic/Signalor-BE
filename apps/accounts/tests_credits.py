"""Credit wallet: arithmetic, idempotency, plan grants, and who can read or change a balance."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts import credits
from apps.accounts.models import (
    CreditLedgerEntry,
    CreditLedgerImmutableError,
    CreditWallet,
    Subscription,
    User,
)
from apps.accounts.views import DodoWebhookView
from apps.admin_console.models import AdminAuditLog
from apps.admin_console.services.tokens import issue_token

CUSTOMER = "owner@acme.com"
LOCMEM = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "credits-tests"}
}


class WalletTests(TestCase):
    def test_staff_grant_then_order_hold_and_release(self):
        credits.adjust_by_staff(CUSTOMER, 1000, reason="Launch offer", actor="staff@optiminastic.com")
        credits.hold_for_order(CUSTOMER, 7, 300)
        self.assertEqual(credits.balance(CUSTOMER), 700)
        credits.release_for_order(7)
        self.assertEqual(credits.balance(CUSTOMER), 1000)
        self.assertEqual(CreditLedgerEntry.objects.count(), 3)

    def test_a_hold_larger_than_the_balance_is_refused_and_changes_nothing(self):
        credits.adjust_by_staff(CUSTOMER, 100, reason="test", actor="s@x.com")
        with self.assertRaises(credits.InsufficientCredits) as ctx:
            credits.hold_for_order(CUSTOMER, 1, 101)
        self.assertEqual((ctx.exception.balance, ctx.exception.needed), (100, 101))
        self.assertEqual(credits.balance(CUSTOMER), 100)
        self.assertFalse(CreditLedgerEntry.objects.filter(kind="order_hold").exists())

    def test_holds_and_releases_are_idempotent_per_order(self):
        credits.adjust_by_staff(CUSTOMER, 500, reason="test", actor="s@x.com")
        credits.hold_for_order(CUSTOMER, 9, 200)
        self.assertIsNone(credits.hold_for_order(CUSTOMER, 9, 200))
        credits.release_for_order(9)
        self.assertIsNone(credits.release_for_order(9))
        self.assertEqual(credits.balance(CUSTOMER), 500)

    def test_releasing_an_order_that_held_nothing_is_a_no_op(self):
        self.assertIsNone(credits.release_for_order(404))

    def test_emails_are_one_wallet_regardless_of_case(self):
        credits.adjust_by_staff("Owner@Acme.com", 50, reason="test", actor="s@x.com")
        self.assertEqual(credits.balance(CUSTOMER), 50)
        self.assertEqual(CreditWallet.objects.count(), 1)

    def test_ledger_rows_cannot_be_edited_or_deleted(self):
        entry = credits.adjust_by_staff(CUSTOMER, 10, reason="test", actor="s@x.com")
        with self.assertRaises(CreditLedgerImmutableError):
            entry.note = "changed"
            entry.save()
        with self.assertRaises(CreditLedgerImmutableError):
            entry.delete()
        with self.assertRaises(CreditLedgerImmutableError):
            CreditLedgerEntry.objects.all().delete()

    def test_staff_adjustment_needs_a_reason_and_a_non_zero_amount(self):
        with self.assertRaises(ValueError):
            credits.adjust_by_staff(CUSTOMER, 10, reason="  ", actor="s@x.com")
        with self.assertRaises(ValueError):
            credits.adjust_by_staff(CUSTOMER, 0, reason="x", actor="s@x.com")

    @override_settings(CREDIT_VALUE_INR=0.40, CREDIT_FX_TO_INR={"INR": 1.0, "USD": 85.0})
    def test_prices_convert_to_credits_rounding_up(self):
        self.assertEqual(credits.credits_for_price(500_000, "INR"), 12_500)  # ₹5,000
        self.assertEqual(credits.credits_for_price(10_000, "USD"), 21_250)  # $100 = ₹8,500
        self.assertEqual(credits.credits_for_price(1, "INR"), 1)
        self.assertEqual(credits.credits_for_price(0, "INR"), 0)
        with self.assertRaises(credits.PriceNotConvertible):
            credits.credits_for_price(100, "JPY")


class PlanGrantTests(TestCase):
    def _webhook(self, handler, payment_id="pay_1"):
        data = {
            "subscription_id": "sub_1",
            "customer": {"email": CUSTOMER},
            "payment_id": payment_id,
            "metadata": {"plan": "pro"},
        }
        view = DodoWebhookView()
        with (
            patch.object(DodoWebhookView, "_save_invoice_record"),
            patch.object(DodoWebhookView, "_prewarm_invoice_cache"),
            patch.object(DodoWebhookView, "_queue_billing_emails"),
            patch.object(DodoWebhookView, "_record_partner_commission"),
            patch("apps.accounts.views.extract_payment_id_from_webhook", return_value=payment_id),
        ):
            getattr(view, handler)(data)

    @override_settings(PLAN_MONTHLY_CREDITS={"pro": 5000})
    def test_activation_and_renewal_grant_once_per_payment(self):
        self._webhook("_handle_subscription_active", "pay_1")
        self._webhook("_handle_subscription_active", "pay_1")  # replayed webhook
        self.assertEqual(credits.balance(CUSTOMER), 5000)
        self._webhook("_handle_subscription_renewed", "pay_2")
        self.assertEqual(credits.balance(CUSTOMER), 10_000)

    @override_settings(PLAN_MONTHLY_CREDITS={"pro": 0})
    def test_no_credits_are_given_until_a_plan_amount_is_set(self):
        self._webhook("_handle_subscription_active", "pay_1")
        self.assertEqual(credits.balance(CUSTOMER), 0)
        self.assertFalse(CreditLedgerEntry.objects.exists())


class _VerifiedClient:
    @staticmethod
    def as_user(email):
        from core.auth.jwt import VerifiedUser

        return patch(
            "rest_framework.request.Request.user",
            new_callable=lambda: property(lambda _self: VerifiedUser(email=email)),
        )


@override_settings(CACHES=LOCMEM)
class CustomerBalanceEndpointTests(TestCase):
    url = "/api/payments/credits/"

    def setUp(self):
        cache.clear()
        credits.adjust_by_staff(CUSTOMER, 250, reason="test", actor="s@x.com")
        credits.adjust_by_staff("other@else.com", 999, reason="test", actor="s@x.com")

    def test_a_caller_sees_only_their_own_wallet(self):
        with _VerifiedClient.as_user(CUSTOMER):
            body = self.client.get(self.url, {"email": "other@else.com"}).json()
        self.assertEqual(body["balance"], 250)
        self.assertEqual(len(body["history"]), 1)

    def test_an_unverified_caller_is_refused(self):
        resp = self.client.get(self.url, {"email": CUSTOMER})
        self.assertEqual(resp.status_code, 401)


@override_settings(CACHES=LOCMEM)
class AdminCreditsEndpointTests(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = User.objects.create_user(
            username="staff", email="staff@optiminastic.com", password="x-y-z-123456", is_staff=True
        )
        Subscription.objects.create(email=CUSTOMER, plan="starter", status="active")
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(self.staff)}")
        self.url = f"/api/admin/users/{CUSTOMER}/credits/"

    def test_staff_can_add_and_remove_credits_and_each_change_is_audited(self):
        resp = self.client.post(self.url, {"delta": 400, "reason": "Early customer"}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["balance"], 400)
        self.client.post(self.url, {"delta": -150, "reason": "Correction"}, format="json")
        self.assertEqual(self.client.get(self.url).json()["balance"], 250)
        logs = AdminAuditLog.objects.filter(action="credits_adjusted", target=CUSTOMER)
        self.assertEqual(logs.count(), 2)
        self.assertEqual(logs.first().actor_email, "staff@optiminastic.com")

    def test_removing_more_than_the_balance_is_a_validation_error(self):
        resp = self.client.post(self.url, {"delta": -1, "reason": "x"}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(credits.balance(CUSTOMER), 0)

    def test_a_reason_is_required(self):
        resp = self.client.post(self.url, {"delta": 10, "reason": ""}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_an_unknown_account_is_404(self):
        self.assertEqual(self.client.get("/api/admin/users/nobody@nowhere.com/credits/").status_code, 404)

    def test_non_staff_cannot_reach_it(self):
        self.client.credentials()
        self.assertIn(self.client.get(self.url).status_code, (401, 403))
        self.assertIn(
            self.client.post(self.url, {"delta": 10, "reason": "x"}, format="json").status_code, (401, 403)
        )
        self.assertEqual(credits.balance(CUSTOMER), 0)
