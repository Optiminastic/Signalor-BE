"""Agency brand quota: one subscription, quantity = brands, limit = what was paid for."""

import json
import os
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts import brand_quota
from apps.accounts.models import PLAN_LIMITS, AccountProfile, Subscription
from apps.accounts.subscription_utils import effective_max_projects, project_limit_reached
from apps.accounts.tests_trial import WebhookTestCase, _fake_dodo
from apps.analyzer.tests.auth_helpers import as_verified
from apps.organizations.models import Organization

AGENCY = "agency@studio-brands.com"
SINGLE = "owner@acme-brand.com"


def _agency(email=AGENCY) -> None:
    AccountProfile.objects.create(email=email, account_type=AccountProfile.AccountType.AGENCY)


def _sub(email, plan, *, quota=1, active=True) -> Subscription:
    return Subscription.objects.create(
        email=email,
        plan=plan,
        brand_quota=quota,
        status=Subscription.Status.ACTIVE if active else Subscription.Status.CANCELED,
    )


def _brand(email, name) -> None:
    Organization.objects.create(name=name, url=f"https://{name}.com", owner_email=email)


class QuantityHelperTests(TestCase):
    def test_checkout_quantity_defaults_to_one(self):
        for raw in (None, "", "abc", "2.5", 0, -3, True):
            self.assertEqual(brand_quota.clamp_brand_quantity(raw), 1, raw)

    def test_checkout_quantity_accepts_numbers_and_digit_strings(self):
        self.assertEqual(brand_quota.clamp_brand_quantity(2), 2)
        self.assertEqual(brand_quota.clamp_brand_quantity(" 3 "), 3)

    def test_checkout_quantity_is_capped(self):
        cap = brand_quota.MAX_BRANDS_PER_CHECKOUT
        self.assertEqual(brand_quota.clamp_brand_quantity(cap + 1), cap)
        self.assertEqual(brand_quota.clamp_brand_quantity(10**9), cap)

    def test_payload_quantity_wins_over_metadata(self):
        data = {"quantity": 3, "metadata": {"brands": "2"}}
        self.assertEqual(brand_quota.brands_from_payload(data), 3)

    def test_payload_falls_back_to_metadata_then_one(self):
        self.assertEqual(brand_quota.brands_from_payload({"metadata": {"brands": "2"}}), 2)
        self.assertEqual(brand_quota.brands_from_payload({"quantity": "junk", "metadata": {"brands": 4}}), 4)
        self.assertEqual(brand_quota.brands_from_payload({}), 1)
        self.assertEqual(brand_quota.brands_from_payload({"metadata": "not a dict"}), 1)

    def test_a_paid_quantity_is_not_capped_at_the_checkout_limit(self):
        data = {"quantity": brand_quota.MAX_BRANDS_PER_CHECKOUT + 5}
        self.assertEqual(brand_quota.brands_from_payload(data), brand_quota.MAX_BRANDS_PER_CHECKOUT + 5)


class BrandLimitTests(TestCase):
    def test_paid_agency_limit_is_the_paid_quantity(self):
        _agency()
        _sub(AGENCY, "agency", quota=2)
        self.assertEqual(effective_max_projects(AGENCY), 2)

    def test_default_quota_is_one_brand(self):
        _agency()
        _sub(AGENCY, "agency")
        self.assertEqual(effective_max_projects(AGENCY), 1)

    def test_unpaid_agency_keeps_the_onboarding_brand_only(self):
        _agency()
        self.assertEqual(effective_max_projects(AGENCY), 1)
        _sub(AGENCY, "agency", quota=3, active=False)
        self.assertEqual(effective_max_projects(AGENCY), 1)

    def test_retired_pro_plan_keeps_its_allowance(self):
        _agency()
        _sub(AGENCY, "pro")
        self.assertEqual(effective_max_projects(AGENCY), PLAN_LIMITS["pro"]["max_agency_projects"])

    def test_quota_on_a_single_brand_plan_grants_nothing(self):
        _agency()
        _sub(AGENCY, "starter", quota=5)
        self.assertEqual(effective_max_projects(AGENCY), 1)

    def test_brand_account_is_capped_at_one_whatever_the_quota(self):
        _sub(SINGLE, "agency", quota=5)
        self.assertEqual(effective_max_projects(SINGLE), 1)


@override_settings(DEBUG=False)
@mock.patch.dict(os.environ, {"DISABLE_PAYMENT": "false", "ENFORCE_PLAN_LIMITS": "true"})
class BrandGateTests(TestCase):
    def test_agency_can_add_brands_up_to_the_quota_and_no_further(self):
        _agency()
        _sub(AGENCY, "agency", quota=2)
        _brand(AGENCY, "first")
        reached, _ = project_limit_reached(AGENCY)
        self.assertFalse(reached)
        _brand(AGENCY, "second")
        reached, message = project_limit_reached(AGENCY)
        self.assertTrue(reached)
        self.assertIn("2 brand", message)

    def test_agency_with_one_paid_brand_is_blocked_on_the_second(self):
        _agency()
        _sub(AGENCY, "agency")
        _brand(AGENCY, "first")
        reached, _ = project_limit_reached(AGENCY)
        self.assertTrue(reached)

    def test_brand_account_cannot_create_a_second_brand(self):
        _sub(SINGLE, "starter")
        _brand(SINGLE, "first")
        reached, message = project_limit_reached(SINGLE)
        self.assertTrue(reached)
        self.assertIn("single brand", message)

    @mock.patch.dict(os.environ, {"ENFORCE_PLAN_LIMITS": "false"})
    def test_brand_account_stays_single_even_with_enforcement_off(self):
        _brand(SINGLE, "first")
        reached, _ = project_limit_reached(SINGLE)
        self.assertTrue(reached)


@mock.patch.dict(
    os.environ,
    {"DODO_PRODUCT_ID_STARTER": "prod_starter", "DODO_PRODUCT_ID_AGENCY": "prod_agency"},
    clear=False,
)
class CheckoutBrandsTests(TestCase):
    def setUp(self):
        self.url = reverse("accounts:create-checkout")

    def _checkout(self, **payload):
        dodo = _fake_dodo()
        with (
            mock.patch.dict(os.environ, {"TRIAL_PERIOD_DAYS": ""}),
            mock.patch("apps.accounts.views._get_dodo", return_value=dodo),
        ):
            resp = self.client.post(self.url, payload, content_type="application/json")
        return resp, dodo.checkout_sessions.create.call_args.kwargs

    def test_agency_checkout_bills_one_unit_per_brand(self):
        resp, kwargs = self._checkout(email=AGENCY, plan="agency", brands=2)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(kwargs["product_cart"], [{"product_id": "prod_agency", "quantity": 2}])
        self.assertEqual(kwargs["metadata"]["brands"], "2")
        self.assertEqual(resp.json()["brands"], 2)

    def test_brands_defaults_to_one(self):
        _, kwargs = self._checkout(email=AGENCY, plan="agency")
        self.assertEqual(kwargs["product_cart"][0]["quantity"], 1)

    def test_brands_is_clamped_and_junk_is_one(self):
        cap = brand_quota.MAX_BRANDS_PER_CHECKOUT
        _, big = self._checkout(email=AGENCY, plan="agency", brands=10**6)
        self.assertEqual(big["product_cart"][0]["quantity"], cap)
        _, junk = self._checkout(email=AGENCY, plan="agency", brands="many")
        self.assertEqual(junk["product_cart"][0]["quantity"], 1)

    def test_brand_plan_ignores_brands(self):
        _, kwargs = self._checkout(email=SINGLE, plan="starter", brands=4)
        self.assertEqual(kwargs["product_cart"][0]["quantity"], 1)
        self.assertEqual(kwargs["metadata"]["brands"], "1")


def _event(type_, *, plan="agency", quantity=None, brands=None, trial=False):
    metadata = {"email": AGENCY, "plan": plan}
    if brands is not None:
        metadata["brands"] = str(brands)
    if trial:
        metadata["trial"] = "1"
    data = {
        "subscription_id": "sub_agency_1",
        "customer": {"customer_id": "cus_agency_1", "email": AGENCY},
        "metadata": metadata,
        "next_billing_date": "2026-12-25T00:00:00Z",
    }
    if quantity is not None:
        data["quantity"] = quantity
    return json.dumps({"type": type_, "data": data}).encode()


class WebhookQuotaTests(WebhookTestCase):
    def quota(self) -> int:
        return Subscription.objects.get(email=AGENCY).brand_quota

    def test_activation_sets_the_quota_from_dodo_quantity(self):
        self.post(_event("subscription.active", quantity=2))
        self.assertEqual(self.quota(), 2)

    def test_dodo_quantity_beats_checkout_metadata(self):
        self.post(_event("subscription.active", quantity=3, brands=2))
        self.assertEqual(self.quota(), 3)

    def test_metadata_is_the_fallback_when_quantity_is_missing(self):
        self.post(_event("subscription.active", brands=2))
        self.assertEqual(self.quota(), 2)

    def test_trial_start_sets_the_quota_too(self):
        self.post(_event("subscription.active", trial=True, brands=2))
        sub = Subscription.objects.get(email=AGENCY)
        self.assertEqual(sub.status, "trialing")
        self.assertEqual(sub.brand_quota, 2)

    def test_single_brand_plan_always_has_a_quota_of_one(self):
        self.post(_event("subscription.active", plan="starter", quantity=4))
        self.assertEqual(self.quota(), 1)

    def test_renewal_does_not_change_the_quota(self):
        self.post(_event("subscription.active", quantity=2))
        self.post(_event("subscription.renewed"))
        self.assertEqual(self.quota(), 2)

    def test_replayed_activation_cannot_lower_the_quota(self):
        self.post(_event("subscription.active", quantity=3))
        self.post(_event("subscription.active", quantity=1))
        self.assertEqual(self.quota(), 3)

    def test_a_new_subscription_sets_the_quota_fresh(self):
        self.post(_event("subscription.active", quantity=3))
        Subscription.objects.filter(email=AGENCY).update(payment_subscription_id="sub_old")
        self.post(_event("subscription.active", quantity=1))
        self.assertEqual(self.quota(), 1)


class StatusBrandFieldsTests(TestCase):
    def _status(self, email):
        with as_verified(email):
            return self.client.get(reverse("accounts:subscription-status")).json()

    def test_status_reports_limit_and_usage(self):
        _agency()
        _sub(AGENCY, "agency", quota=2)
        _brand(AGENCY, "first")
        body = self._status(AGENCY)
        self.assertEqual(body["brand_limit"], 2)
        self.assertEqual(body["brands_used"], 1)

    def test_status_for_an_unknown_email_is_one_brand_none_used(self):
        body = self._status("nobody@nowhere-brand.com")
        self.assertEqual(body["brand_limit"], 1)
        self.assertEqual(body["brands_used"], 0)
