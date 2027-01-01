"""The five new paid plans (Basic, Plus, Max, Agency Basic, Agency Plus) and their Dodo products.

A plan is only for sale when its Dodo product id is set in the environment, so adding the
plans changes nothing for customers until someone creates the products and sets the ids.
"""

import os
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.accounts import plan_products
from apps.accounts.models import PLAN_LIMITS, AccountProfile, Subscription
from apps.accounts.tests_payments import BUYER, _fake_dodo_with_checkout
from apps.accounts.views import KNOWN_PLANS, SELLABLE_PLANS

NEW_PLANS = ("basic", "plus", "max", "agency_basic", "agency_plus")
FREE_MAIL = "someone@gmail.com"
AGENCY_OWNER = "owner@acme-agency.com"
IDS = {
    "DODO_PRODUCT_ID_PLUS_INR": "pdt_plus_inr",
    "DODO_PRODUCT_ID_PLUS_USD": "pdt_plus_usd",
    "DODO_PRODUCT_ID_BASIC_GBP": "pdt_basic_gbp",
    "DODO_PRODUCT_ID_AGENCY_BASIC_USD": "pdt_agency_basic_usd",
}


class PlanProductTests(SimpleTestCase):
    def test_the_currency_follows_the_request_then_the_country(self):
        self.assertEqual(plan_products.currency_for("", "gbp"), "GBP")
        self.assertEqual(plan_products.currency_for("IN", ""), "INR")
        self.assertEqual(plan_products.currency_for("gb", ""), "GBP")
        self.assertEqual(plan_products.currency_for("DE", ""), "USD")
        self.assertEqual(plan_products.currency_for("", ""), "USD")
        self.assertEqual(plan_products.currency_for("IN", "EUR"), "INR")  # not one we sell in

    @mock.patch.dict(os.environ, IDS, clear=False)
    def test_a_product_is_the_one_set_for_that_plan_and_currency(self):
        self.assertEqual(plan_products.product_id_for("plus", "INR"), "pdt_plus_inr")
        self.assertEqual(plan_products.product_id_for("agency_basic", "USD"), "pdt_agency_basic_usd")

    @mock.patch.dict(os.environ, IDS, clear=False)
    def test_a_plan_is_never_sold_in_a_currency_it_has_no_product_for(self):
        # A visitor shown a price in pounds must not be charged in dollars.
        self.assertEqual(plan_products.product_id_for("plus", "GBP"), "")
        self.assertEqual(plan_products.product_id_for("basic", "USD"), "")
        self.assertEqual(plan_products.product_id_for("max", "INR"), "")

    @mock.patch.dict(os.environ, IDS, clear=False)
    def test_availability_lists_only_plans_and_currencies_that_have_a_product(self):
        self.assertEqual(
            plan_products.availability(),
            {
                "basic": ["GBP"],
                "plus": ["INR", "USD"],
                "agency_basic": ["USD"],
            },
        )


class NewPlanLimitTests(SimpleTestCase):
    def test_every_new_plan_has_limits(self):
        for plan in NEW_PLANS:
            self.assertIn(plan, PLAN_LIMITS)
            self.assertIn(plan, Subscription.Plan.values)

    def test_prompts_come_from_the_catalogue(self):
        self.assertEqual(PLAN_LIMITS["basic"]["max_prompts"], 10)
        self.assertEqual(PLAN_LIMITS["plus"]["max_prompts"], 20)
        self.assertEqual(PLAN_LIMITS["max"]["max_prompts"], 50)

    def test_agency_plans_hold_the_brands_the_sheet_gives_them(self):
        self.assertEqual(PLAN_LIMITS["agency_basic"]["max_agency_projects"], 3)
        self.assertEqual(PLAN_LIMITS["agency_plus"]["max_agency_projects"], 5)
        self.assertEqual(PLAN_LIMITS["plus"]["max_projects"], 1)

    def test_the_ai_budget_covers_the_plan_used_in_full(self):
        # 50 prompts checked every day cost about $115 a month; the old flat $25 stopped Max in a week.
        for plan, at_least in (("max", 115), ("brand_max", 115), ("agency_plus", 60)):
            self.assertGreaterEqual(PLAN_LIMITS[plan]["max_llm_spend_usd"], at_least, plan)
        for plan in ("basic", "plus", "agency_basic"):
            self.assertEqual(PLAN_LIMITS[plan]["max_llm_spend_usd"], 25.0, plan)

    def test_credits_come_from_the_catalogue(self):
        credits = settings.PLAN_MONTHLY_CREDITS
        self.assertEqual((credits["basic"], credits["plus"], credits["max"]), (500, 3_000, 5_000))
        self.assertEqual(credits["brand_max"], 50_000)
        self.assertEqual((credits["agency_basic"], credits["agency_plus"]), (500, 3_000))

    def test_the_webhook_and_checkout_know_the_new_plans(self):
        for plan in NEW_PLANS:
            self.assertIn(plan, KNOWN_PLANS)
            self.assertIn(plan, SELLABLE_PLANS)


@mock.patch.dict(os.environ, IDS, clear=False)
class NewPlanCheckoutTests(TestCase):
    def setUp(self):
        self.url = reverse("accounts:create-checkout")
        self.dodo = _fake_dodo_with_checkout()
        AccountProfile.objects.create(email=AGENCY_OWNER, account_type="agency")

    def _checkout(self, **payload):
        with mock.patch("apps.accounts.views._get_dodo", return_value=self.dodo):
            return self.client.post(self.url, payload, content_type="application/json")

    def _product_sent(self) -> str:
        cart = self.dodo.checkout_sessions.create.call_args.kwargs["product_cart"]
        return cart[0]["product_id"]

    def test_a_plan_with_a_product_in_the_currency_is_sold(self):
        resp = self._checkout(email=BUYER, plan="plus", currency="INR")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._product_sent(), "pdt_plus_inr")

    def test_the_country_picks_the_currency_when_none_is_sent(self):
        self._checkout(email=BUYER, plan="basic", country="GB")
        self.assertEqual(self._product_sent(), "pdt_basic_gbp")

    def test_one_unit_is_bought_whatever_the_brands_field_says(self):
        self._checkout(email=AGENCY_OWNER, plan="agency_basic", brands=9)
        cart = self.dodo.checkout_sessions.create.call_args.kwargs["product_cart"]
        self.assertEqual(cart[0]["quantity"], 1)

    def test_the_plan_travels_in_the_metadata_for_the_webhook(self):
        self._checkout(email=BUYER, plan="plus", currency="USD")
        meta = self.dodo.checkout_sessions.create.call_args.kwargs["metadata"]
        self.assertEqual(meta["plan"], "plus")

    def test_a_plan_without_a_product_is_not_on_sale_yet(self):
        resp = self._checkout(email=BUYER, plan="brand_max", currency="USD")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("not on sale", resp.json()["error"])
        self.dodo.checkout_sessions.create.assert_not_called()

    def test_agency_plans_need_a_work_email(self):
        resp = self._checkout(email=FREE_MAIL, plan="agency_basic", currency="USD")
        self.assertEqual(resp.status_code, 403)
        self.assertIn("work email", resp.json()["error"])
        self.dodo.checkout_sessions.create.assert_not_called()

    def test_the_ladder_plans_may_be_bought_with_any_email(self):
        resp = self._checkout(email=FREE_MAIL, plan="plus", currency="USD")
        self.assertEqual(resp.status_code, 200)

    def test_a_brand_cannot_buy_the_individual_max_at_a_tenth_of_its_own(self):
        with mock.patch.dict(os.environ, {"DODO_PRODUCT_ID_MAX_USD": "pdt_max_usd"}):
            resp = self._checkout(email=BUYER, plan="max", currency="USD")
        self.assertEqual(resp.status_code, 403)
        self.assertIn("not for brand accounts", resp.json()["error"])
        self.dodo.checkout_sessions.create.assert_not_called()

    def test_an_individual_buys_the_individual_max(self):
        with mock.patch.dict(os.environ, {"DODO_PRODUCT_ID_MAX_USD": "pdt_max_usd"}):
            resp = self._checkout(email=FREE_MAIL, plan="max", currency="USD")
        self.assertEqual(resp.status_code, 200)

    def test_an_account_that_is_not_an_agency_cannot_buy_an_agency_plan(self):
        resp = self._checkout(email=BUYER, plan="agency_basic", currency="USD")
        self.assertEqual(resp.status_code, 403)
        self.assertIn("not for brand accounts", resp.json()["error"])
        self.dodo.checkout_sessions.create.assert_not_called()

    def test_an_agency_cannot_buy_a_single_brand_plan(self):
        resp = self._checkout(email=AGENCY_OWNER, plan="plus", currency="USD")
        self.assertEqual(resp.status_code, 403)
        self.assertIn("not for agency accounts", resp.json()["error"])

    def test_checkout_still_never_writes_the_plan(self):
        self._checkout(email=BUYER, plan="plus", currency="USD")
        self.assertFalse(Subscription.objects.filter(email=BUYER).exists())


@mock.patch.dict(os.environ, IDS, clear=False)
class AvailabilityEndpointTests(TestCase):
    def test_anyone_can_see_what_is_on_sale_but_never_a_product_id(self):
        resp = self.client.get(reverse("accounts:plan-availability"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["plans"]["plus"], ["INR", "USD"])
        self.assertNotIn("pdt_", resp.content.decode())
