"""The free months given for a first analysis: who gets them, for which site, and when they end."""

import os
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from .free_grant import GRANT_DAYS, SITE_USED_MESSAGE, is_free_grant_eligible, site_key, try_free_grant
from .models import AccountProfile, Subscription
from .subscription_utils import analysis_allowed_for_email, effective_plan_key
from .views import _lifecycle_status_fields

EMAIL = "new.user@example.com"
SITE = "https://www.acme.com/pricing"


class SiteKeyTests(SimpleTestCase):
    def test_one_key_per_website_however_it_is_typed(self):
        for typed in ("https://www.Acme.com/a?x=1", "acme.com", "http://acme.com:8080/"):
            self.assertEqual(site_key(typed), "acme.com")

    def test_an_unreadable_url_has_no_key(self):
        self.assertEqual(site_key(""), "")


@patch("apps.accounts.free_grant.GRANT_ENABLED", True)
@patch.dict(os.environ, {"SUBSCRIPTION_REQUIRED": "true"})
class FreeGrantTests(TestCase):
    def test_first_analysis_gives_ninety_days_of_self_serve(self):
        self.assertEqual(analysis_allowed_for_email(EMAIL, SITE), (True, ""))
        sub = Subscription.objects.get(email=EMAIL)
        self.assertEqual((sub.plan, sub.status, sub.free_grant_site), ("starter", "trialing", "acme.com"))
        left = sub.current_period_end - timezone.now()
        self.assertAlmostEqual(left.days, GRANT_DAYS, delta=1)
        self.assertTrue(sub.is_active)

    def test_the_second_analysis_reuses_the_grant(self):
        analysis_allowed_for_email(EMAIL, SITE)
        self.assertTrue(analysis_allowed_for_email(EMAIL, SITE)[0])
        self.assertEqual(Subscription.objects.filter(email=EMAIL).count(), 1)

    def test_no_site_no_grant(self):
        allowed, message = analysis_allowed_for_email(EMAIL, "")
        self.assertFalse(allowed)
        self.assertIn("checkout", message)
        self.assertFalse(Subscription.objects.exists())

    def test_a_website_is_granted_once_even_to_a_new_email(self):
        analysis_allowed_for_email(EMAIL, SITE)
        self.assertEqual(try_free_grant("other@example.com", "acme.com"), (False, SITE_USED_MESSAGE))
        allowed, message = analysis_allowed_for_email("other@example.com", "https://acme.com")
        self.assertEqual((allowed, message), (False, SITE_USED_MESSAGE))

    def test_agencies_and_internal_emails_get_no_grant(self):
        AccountProfile.objects.create(email="agency@example.com", account_type="agency")
        self.assertFalse(is_free_grant_eligible("agency@example.com"))
        self.assertFalse(is_free_grant_eligible("dev@optiminastic.com"))

    def test_an_existing_subscription_row_is_never_replaced(self):
        Subscription.objects.create(email=EMAIL, status="canceled")
        self.assertFalse(is_free_grant_eligible(EMAIL))
        self.assertFalse(analysis_allowed_for_email(EMAIL, SITE)[0])

    def test_nothing_is_granted_when_subscriptions_are_not_required(self):
        with patch.dict(os.environ, {"SUBSCRIPTION_REQUIRED": "false"}):
            self.assertFalse(is_free_grant_eligible(EMAIL))
            self.assertTrue(analysis_allowed_for_email(EMAIL, SITE)[0])
        self.assertFalse(Subscription.objects.exists())


@patch("apps.accounts.free_grant.GRANT_ENABLED", True)
@patch.dict(os.environ, {"SUBSCRIPTION_REQUIRED": "true"})
class FreeGrantEndTests(TestCase):
    def _granted(self):
        analysis_allowed_for_email(EMAIL, SITE)
        return Subscription.objects.get(email=EMAIL)

    def test_it_ends_on_its_own(self):
        sub = self._granted()
        Subscription.objects.filter(pk=sub.pk).update(
            current_period_end=timezone.now() - timedelta(minutes=1)
        )
        sub.refresh_from_db()
        self.assertFalse(sub.is_active)
        allowed, message = analysis_allowed_for_email(EMAIL, SITE)
        self.assertFalse(allowed)
        self.assertIn("not active", message)
        self.assertEqual(effective_plan_key(EMAIL), "starter")

    def test_a_paid_subscription_is_not_cut_off_by_the_grant_date(self):
        sub = self._granted()
        Subscription.objects.filter(pk=sub.pk).update(
            payment_subscription_id="sub_123",
            status="active",
            current_period_end=timezone.now() - timedelta(days=1),
        )
        sub.refresh_from_db()
        self.assertFalse(sub.is_free_grant)
        self.assertTrue(sub.is_active)


@patch("apps.accounts.free_grant.GRANT_ENABLED", True)
@patch.dict(os.environ, {"SUBSCRIPTION_REQUIRED": "true"})
class FreeGrantStatusTests(TestCase):
    def test_a_new_account_is_told_how_many_free_days_the_first_analysis_unlocks(self):
        fields = _lifecycle_status_fields(EMAIL)
        self.assertEqual((fields["free_grant_days"], fields["is_free_grant"]), (GRANT_DAYS, False))

    def test_a_granted_account_is_marked_and_offered_nothing_more(self):
        analysis_allowed_for_email(EMAIL, SITE)
        sub = Subscription.objects.get(email=EMAIL)
        fields = _lifecycle_status_fields(EMAIL, sub)
        self.assertEqual((fields["free_grant_days"], fields["is_free_grant"]), (0, True))


@patch.dict(os.environ, {"SUBSCRIPTION_REQUIRED": "true"})
class FreeGrantSwitchedOffTests(TestCase):
    """New accounts no longer get the 90 days: they run one free analysis instead."""

    def test_nothing_is_granted_and_nothing_is_offered(self):
        self.assertEqual(analysis_allowed_for_email(EMAIL, SITE)[0], False)
        self.assertFalse(Subscription.objects.exists())
        self.assertEqual(_lifecycle_status_fields(EMAIL)["free_grant_days"], 0)
