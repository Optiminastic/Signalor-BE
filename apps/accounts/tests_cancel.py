"""Self-serve cancellation: stops renewal at the end of the trial or paid period."""

from unittest import mock

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Subscription
from apps.accounts.tests_trial import BUYER, WebhookTestCase, _event
from apps.analyzer.tests.auth_helpers import as_verified

OTHER = "other@acme-brand.com"


class CancelSubscriptionTests(TestCase):
    def setUp(self):
        self.url = reverse("accounts:cancel-subscription")
        self.dodo = mock.Mock()
        patcher = mock.patch("apps.accounts.views._get_dodo", return_value=self.dodo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _subscription(self, email=BUYER, status="trialing", dodo_id="sub_1"):
        return Subscription.objects.create(
            email=email,
            status=status,
            payment_subscription_id=dodo_id,
            current_period_end="2026-12-25T00:00:00Z",
        )

    def _cancel(self, as_email=BUYER, **body):
        with as_verified(as_email):
            return self.client.post(self.url, body, content_type="application/json")

    def test_cancel_stops_renewal_but_keeps_access_until_the_period_ends(self):
        self._subscription()
        resp = self._cancel()
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["cancel_at_period_end"])
        self.dodo.subscriptions.update.assert_called_once_with(
            "sub_1", cancel_at_next_billing_date=True, cancel_reason="cancelled_by_customer"
        )
        sub = Subscription.objects.get(email=BUYER)
        self.assertTrue(sub.cancel_at_period_end)
        self.assertTrue(sub.is_active)

    def test_cancelling_twice_only_calls_dodo_once(self):
        self._subscription()
        self._cancel()
        resp = self._cancel()
        self.assertEqual(resp.status_code, 200)
        self.dodo.subscriptions.update.assert_called_once()

    def test_an_unverified_request_cannot_cancel_anyone(self):
        self._subscription()
        resp = self.client.post(self.url, {"email": BUYER}, content_type="application/json")
        self.assertEqual(resp.status_code, 401)
        self.dodo.subscriptions.update.assert_not_called()
        self.assertFalse(Subscription.objects.get(email=BUYER).cancel_at_period_end)

    def test_the_body_email_is_ignored_for_a_verified_caller(self):
        self._subscription()
        resp = self._cancel(as_email=OTHER, email=BUYER)
        self.assertEqual(resp.status_code, 404)
        self.dodo.subscriptions.update.assert_not_called()
        self.assertFalse(Subscription.objects.get(email=BUYER).cancel_at_period_end)

    def test_nothing_to_cancel_returns_404(self):
        self.assertEqual(self._cancel().status_code, 404)
        self._subscription(email=OTHER, dodo_id="")
        self.assertEqual(self._cancel(as_email=OTHER).status_code, 404)
        self._subscription(email="gone@acme-brand.com", status="canceled")
        self.assertEqual(self._cancel(as_email="gone@acme-brand.com").status_code, 404)
        self.dodo.subscriptions.update.assert_not_called()

    def test_a_failed_dodo_call_leaves_our_state_unchanged(self):
        self._subscription()
        self.dodo.subscriptions.update.side_effect = RuntimeError("dodo is down")
        resp = self._cancel()
        self.assertEqual(resp.status_code, 502)
        self.assertFalse(Subscription.objects.get(email=BUYER).cancel_at_period_end)

    def test_status_api_reports_the_pending_cancellation(self):
        self._subscription()
        self._cancel()
        with as_verified(BUYER):
            body = self.client.get(reverse("accounts:subscription-status")).json()
        self.assertTrue(body["cancel_at_period_end"])

    def test_status_api_reports_no_cancellation_by_default(self):
        self._subscription()
        with as_verified(BUYER):
            body = self.client.get(reverse("accounts:subscription-status")).json()
        self.assertFalse(body["cancel_at_period_end"])


class ResubscribeClearsCancellationTests(WebhookTestCase):
    def _cancelled_subscription(self):
        Subscription.objects.create(
            email=BUYER, status="canceled", cancel_at_period_end=True, payment_subscription_id="old"
        )

    def test_a_new_paid_activation_clears_the_pending_cancellation(self):
        self._cancelled_subscription()
        self.post(_event("subscription.active", payment_id="pay_9"))
        self.assertFalse(self.sub().cancel_at_period_end)

    def test_a_new_trial_start_clears_the_pending_cancellation(self):
        Subscription.objects.create(email=BUYER, status="unpaid", cancel_at_period_end=True)
        self.post(_event("subscription.active", trial=True))
        self.assertFalse(self.sub().cancel_at_period_end)
