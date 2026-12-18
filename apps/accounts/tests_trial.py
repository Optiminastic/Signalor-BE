"""Seven-day free trial: switch, eligibility, checkout, webhooks and status API."""

import os
from unittest import mock

from django.test import TestCase

from apps.accounts import trial
from apps.accounts.models import Subscription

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
