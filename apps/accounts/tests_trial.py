"""Seven-day free trial: switch, eligibility, checkout, webhooks and status API."""

import json
import os
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from apps.accounts import trial
from apps.accounts.models import InvoiceRecord, Subscription
from apps.accounts.tests_payments import WEBHOOK_SECRET, _sign
from apps.accounts.views import DodoWebhookView
from apps.analyzer.tests.auth_helpers import as_verified

BUYER = "buyer@acme-brand.com"
INTERNAL = "devops@optiminastic.com"


class TrialSwitchTests(TestCase):
    def _days(self, value):
        with mock.patch.dict(os.environ, {"TRIAL_PERIOD_DAYS": value}):
            return trial.trial_period_days()

    def test_unset_or_blank_means_off(self):
        self.assertEqual(self._days(""), 0)

    def test_seven_means_seven(self):
        self.assertEqual(self._days("7"), 7)

    def test_garbage_zero_negative_and_too_long_mean_off(self):
        for value in ("abc", "0", "-3", "31", "7.5"):
            self.assertEqual(self._days(value), 0, value)


class TrialEligibilityTests(TestCase):
    def test_new_email_is_eligible(self):
        self.assertTrue(trial.is_trial_eligible(BUYER))

    def test_email_case_and_spaces_are_normalised(self):
        self.assertTrue(trial.is_trial_eligible("  Buyer@Acme-Brand.com "))

    def test_unpaid_row_without_billing_ids_is_eligible(self):
        Subscription.objects.create(email=BUYER, status=Subscription.Status.UNPAID)
        self.assertTrue(trial.is_trial_eligible(BUYER))

    def test_dodo_subscription_id_blocks(self):
        Subscription.objects.create(email=BUYER, payment_subscription_id="sub_1")
        self.assertFalse(trial.is_trial_eligible(BUYER))

    def test_dodo_customer_id_blocks(self):
        Subscription.objects.create(email=BUYER, payment_customer_id="cus_1")
        self.assertFalse(trial.is_trial_eligible(BUYER))

    def test_legacy_stripe_customer_blocks(self):
        Subscription.objects.create(email=BUYER, stripe_customer_id="cus_old")
        self.assertFalse(trial.is_trial_eligible(BUYER))

    def test_internal_and_empty_emails_are_not_eligible(self):
        self.assertFalse(trial.is_trial_eligible(INTERNAL))
        self.assertFalse(trial.is_trial_eligible(""))

    def test_trial_days_for_needs_the_switch_and_eligibility(self):
        with mock.patch.dict(os.environ, {"TRIAL_PERIOD_DAYS": "7"}):
            self.assertEqual(trial.trial_days_for(BUYER), 7)
            self.assertEqual(trial.trial_days_for(INTERNAL), 0)
        with mock.patch.dict(os.environ, {"TRIAL_PERIOD_DAYS": ""}):
            self.assertEqual(trial.trial_days_for(BUYER), 0)


class PayloadHelperTests(TestCase):
    def test_payment_amount_reads_payment_fields_only(self):
        self.assertEqual(trial.payment_amount({"total_amount": 7999}), 7999)
        self.assertEqual(trial.payment_amount({"amount": "0"}), 0)
        self.assertIsNone(trial.payment_amount({"recurring_pre_tax_amount": 7999}))
        self.assertIsNone(trial.payment_amount({"total_amount": True}))
        self.assertIsNone(trial.payment_amount({}))

    def test_period_end_parses_or_returns_none(self):
        parsed = trial.period_end({"next_billing_date": "2026-12-25T00:00:00Z"})
        self.assertEqual((parsed.year, parsed.month, parsed.day), (2026, 12, 25))
        self.assertIsNone(trial.period_end({"next_billing_date": "not a date"}))
        self.assertIsNone(trial.period_end({}))

    def test_is_trial_start_needs_the_flag_and_no_prior_charge(self):
        fresh = Subscription(email=BUYER, status=Subscription.Status.UNPAID)
        self.assertTrue(trial.is_trial_start({"trial": "1"}, fresh))
        self.assertFalse(trial.is_trial_start({}, fresh))
        self.assertFalse(trial.is_trial_start("not a dict", fresh))
        charged = Subscription(
            email=BUYER, status=Subscription.Status.ACTIVE, last_invoice_payment_id="pay_1"
        )
        self.assertFalse(trial.is_trial_start({"trial": "1"}, charged))


def _fake_dodo():
    session = mock.Mock()
    session.checkout_url = "https://checkout.dodopayments.test/session"
    client = mock.Mock()
    client.checkout_sessions.create.return_value = session
    return client


@mock.patch.dict(
    os.environ,
    {"DODO_PRODUCT_ID_STARTER": "prod_starter", "DODO_PRODUCT_ID_AGENCY": "prod_agency"},
    clear=False,
)
class TrialCheckoutTests(TestCase):
    def setUp(self):
        self.url = reverse("accounts:create-checkout")

    def _checkout(self, trial_days: str, **payload):
        dodo = _fake_dodo()
        env = {"TRIAL_PERIOD_DAYS": trial_days}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("apps.accounts.views._get_dodo", return_value=dodo),
        ):
            resp = self.client.post(self.url, payload, content_type="application/json")
        return resp, dodo.checkout_sessions.create.call_args.kwargs

    def test_eligible_account_gets_a_seven_day_trial(self):
        resp, kwargs = self._checkout("7", email=BUYER, plan="starter")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(kwargs["subscription_data"], {"trial_period_days": 7})
        self.assertEqual(kwargs["metadata"]["trial"], "1")
        self.assertEqual(resp.json()["trial_days"], 7)

    def test_agency_plan_also_gets_the_trial(self):
        _, kwargs = self._checkout("7", email=BUYER, plan="agency")
        self.assertEqual(kwargs["subscription_data"], {"trial_period_days": 7})

    def test_no_trial_when_the_switch_is_off(self):
        resp, kwargs = self._checkout("", email=BUYER, plan="starter")
        self.assertNotIn("subscription_data", kwargs)
        self.assertNotIn("trial", kwargs["metadata"])
        self.assertEqual(resp.json()["trial_days"], 0)

    def test_returning_subscriber_pays_from_day_one(self):
        Subscription.objects.create(email=BUYER, payment_subscription_id="sub_old")
        _, kwargs = self._checkout("7", email=BUYER, plan="starter")
        self.assertNotIn("subscription_data", kwargs)

    def test_internal_email_gets_no_trial(self):
        _, kwargs = self._checkout("7", email=INTERNAL, plan="starter")
        self.assertNotIn("subscription_data", kwargs)


PAID_SIDE_EFFECTS = (
    "_grant_plan_credits",
    "_queue_billing_emails",
    "_save_invoice_record",
    "_record_partner_commission",
)


def _event(type_, *, plan="starter", trial=False, payment_id="", amount=None):
    data = {
        "subscription_id": "sub_trial_1",
        "customer": {"customer_id": "cus_trial_1", "email": BUYER},
        "metadata": {"email": BUYER, "plan": plan, **({"trial": "1"} if trial else {})},
        "next_billing_date": "2026-12-25T00:00:00Z",
    }
    if payment_id:
        data["payment_id"] = payment_id
    if amount is not None:
        data["total_amount"] = amount
    return json.dumps({"type": type_, "data": data}).encode()


class WebhookTestCase(TestCase):
    """Posts signed events with every paid side effect replaced by a mock."""

    def setUp(self):
        env = mock.patch.dict(os.environ, {"DODO_WEBHOOK_SECRET": WEBHOOK_SECRET})
        env.start()
        self.addCleanup(env.stop)
        self.url = reverse("accounts:dodo-webhook")
        self.sequence = 0
        self.fx = {}
        for name in PAID_SIDE_EFFECTS:
            patcher = mock.patch.object(DodoWebhookView, name)
            self.fx[name] = patcher.start()
            self.addCleanup(patcher.stop)
        referee = mock.patch("apps.referrals.services.on_referee_first_payment")
        self.fx["referee"] = referee.start()
        self.addCleanup(referee.stop)

    def post(self, body: bytes):
        self.sequence += 1
        headers = _sign(body, msg_id=f"msg_{self.sequence}")
        return self.client.post(self.url, body, content_type="application/json", **headers)

    def sub(self) -> Subscription:
        return Subscription.objects.get(email=BUYER)

    def assert_no_paid_side_effects(self):
        for fake in self.fx.values():
            fake.assert_not_called()


class TrialStartWebhookTests(WebhookTestCase):
    def test_trial_start_is_trialing_with_no_paid_side_effects(self):
        resp = self.post(_event("subscription.active", trial=True))
        self.assertEqual(resp.status_code, 200)
        sub = self.sub()
        self.assertEqual(sub.status, "trialing")
        self.assertTrue(sub.is_active)
        self.assertEqual(sub.plan, "starter")
        self.assertEqual(sub.payment_subscription_id, "sub_trial_1")
        self.assertEqual(sub.current_period_end.day, 25)
        self.assertEqual(InvoiceRecord.objects.count(), 0)
        self.assert_no_paid_side_effects()

    def test_replayed_trial_start_is_harmless(self):
        body = _event("subscription.active", trial=True)
        self.post(body)
        self.post(body)
        self.assertEqual(self.sub().status, "trialing")
        self.assert_no_paid_side_effects()

    def test_activation_without_the_trial_flag_is_unchanged(self):
        self.post(_event("subscription.active", payment_id="pay_1"))
        self.assertEqual(self.sub().status, "active")
        self.fx["_grant_plan_credits"].assert_called_once()
        self.fx["referee"].assert_called_once()

    def test_trial_flag_after_the_first_charge_is_a_normal_activation(self):
        Subscription.objects.create(
            email=BUYER, status="active", last_invoice_payment_id="pay_1", plan="starter"
        )
        self.post(_event("subscription.active", trial=True, payment_id="pay_2"))
        self.assertEqual(self.sub().status, "active")
        self.fx["_save_invoice_record"].assert_called_once()


class FirstChargeWebhookTests(WebhookTestCase):
    def setUp(self):
        super().setUp()
        Subscription.objects.create(
            email=BUYER, status="trialing", plan="starter", payment_subscription_id="sub_trial_1"
        )

    def test_renewed_completes_the_trial_and_runs_first_payment_effects_once(self):
        self.post(_event("subscription.renewed", payment_id="pay_first"))
        self.assertEqual(self.sub().status, "active")
        self.fx["referee"].assert_called_once_with(BUYER)
        self.fx["_record_partner_commission"].assert_called_once()
        self.assertIs(self.fx["_queue_billing_emails"].call_args.kwargs["is_renewal"], False)
        self.fx["_grant_plan_credits"].assert_called_once()

    def test_renewed_on_an_active_subscription_is_still_a_renewal(self):
        Subscription.objects.filter(email=BUYER).update(status="active")
        self.post(_event("subscription.renewed", payment_id="pay_2"))
        self.fx["referee"].assert_not_called()
        self.fx["_record_partner_commission"].assert_not_called()
        self.assertIs(self.fx["_queue_billing_emails"].call_args.kwargs["is_renewal"], True)

    def test_zero_amount_payment_during_a_trial_changes_nothing(self):
        self.post(_event("payment.succeeded", payment_id="pay_zero", amount=0))
        self.assertEqual(self.sub().status, "trialing")
        self.assertEqual(InvoiceRecord.objects.count(), 0)
        self.assertEqual(self.sub().last_invoice_payment_id, "")

    def test_payment_without_an_amount_during_a_trial_changes_nothing(self):
        self.post(_event("payment.succeeded", payment_id="pay_unknown"))
        self.assertEqual(self.sub().status, "trialing")
        self.assertEqual(self.sub().last_invoice_payment_id, "")
        self.assertEqual(InvoiceRecord.objects.count(), 0)

    def test_trial_start_replayed_after_an_unconfirmed_payment_stays_a_trial(self):
        self.post(_event("payment.succeeded", payment_id="pay_unknown"))
        self.post(_event("subscription.active", trial=True))
        self.assertEqual(self.sub().status, "trialing")
        self.fx["_grant_plan_credits"].assert_not_called()

    def test_charged_payment_completes_the_trial(self):
        self.post(_event("payment.succeeded", payment_id="pay_first", amount=7999))
        self.assertEqual(self.sub().status, "active")
        self.fx["referee"].assert_called_once_with(BUYER)
        self.fx["_record_partner_commission"].assert_called_once()

    def test_payment_then_renewed_runs_first_payment_effects_only_once(self):
        self.post(_event("payment.succeeded", payment_id="pay_first", amount=7999))
        self.post(_event("subscription.renewed", payment_id="pay_first"))
        self.assertEqual(self.sub().status, "active")
        self.fx["referee"].assert_called_once()
        self.fx["_record_partner_commission"].assert_called_once()

    def test_payment_without_an_amount_still_activates_a_non_trial_subscription(self):
        Subscription.objects.filter(email=BUYER).update(status="unpaid")
        self.post(_event("payment.succeeded", payment_id="pay_legacy"))
        self.assertEqual(self.sub().status, "active")


class TrialStatusTests(TestCase):
    def setUp(self):
        self.url = reverse("accounts:subscription-status")

    def _status(self, email, trial_days="7"):
        with mock.patch.dict(os.environ, {"TRIAL_PERIOD_DAYS": trial_days}):
            with as_verified(email):
                return self.client.get(self.url).json()

    def test_new_account_is_offered_the_trial(self):
        body = self._status(BUYER)
        self.assertEqual(body["trial_days"], 7)
        self.assertIsNone(body["trial_ends_at"])

    def test_switch_off_offers_nothing(self):
        self.assertEqual(self._status(BUYER, trial_days="")["trial_days"], 0)

    def test_trialing_account_shows_when_the_trial_ends(self):
        Subscription.objects.create(
            email=BUYER,
            status="trialing",
            payment_subscription_id="sub_1",
            current_period_end=trial.period_end({"next_billing_date": "2026-12-25T00:00:00Z"}),
        )
        body = self._status(BUYER)
        self.assertEqual(body["trial_days"], 0)
        self.assertTrue(body["trial_ends_at"].startswith("2026-12-25"))

    def test_active_account_has_no_trial_end(self):
        Subscription.objects.create(email=BUYER, status="active", payment_subscription_id="sub_1")
        self.assertIsNone(self._status(BUYER)["trial_ends_at"])

    def test_internal_account_is_never_offered_a_trial(self):
        self.assertEqual(self._status(INTERNAL)["trial_days"], 0)
