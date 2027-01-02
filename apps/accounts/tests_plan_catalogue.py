"""
The plan catalogue: the ladders each kind of account sees. Pure data, no database.

Run: python manage.py test apps.accounts.tests_plan_catalogue --settings=config.settings.test
"""

from django.test import SimpleTestCase

from . import plan_catalogue as catalogue
from .plan_catalogue import AGENCY, BRAND, INDIVIDUAL


def by_key(kind: str) -> dict:
    return {plan.key: plan for plan in catalogue.plans_for(kind)}


class LadderTests(SimpleTestCase):
    def test_individual_and_brand_share_free_basic_and_plus(self):
        self.assertEqual(catalogue.plans_for(INDIVIDUAL)[:3], catalogue.plans_for(BRAND)[:3])

    def test_each_has_its_own_max_as_the_sheet_says(self):
        own, brand = by_key(INDIVIDUAL)["max"], by_key(BRAND)["brand_max"]
        self.assertEqual(
            (own.price_inr, own.list_price_inr, own.pages, own.credits), (25_000, 50_000, 100, 5_000)
        )
        self.assertEqual(
            (brand.price_inr, brand.list_price_inr, brand.pages, brand.credits),
            (250_000, 500_000, 1_000, 50_000),
        )
        self.assertEqual((own.prompts, own.cadence), (brand.prompts, brand.cadence))

    def test_every_plan_is_listed_once(self):
        keys = [plan.key for plan in catalogue.ALL_PLANS]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertIn("brand_max", [plan.key for plan in catalogue.PAID_PLANS])

    def test_the_ladder_runs_free_basic_plus_max(self):
        keys = [plan.key for plan in catalogue.plans_for(INDIVIDUAL)]
        self.assertEqual(keys, ["free", "basic", "plus", "max"])

    def test_basic_matches_the_sheet(self):
        basic = by_key(INDIVIDUAL)["basic"]
        self.assertEqual((basic.price_inr, basic.pages, basic.prompts), (2_500, 5, 10))
        self.assertEqual((basic.cadence, basic.credits, basic.free_articles), ("biweekly", 500, 1))
        self.assertIsNone(basic.list_price_inr)

    def test_plus_and_max_carry_a_struck_price(self):
        plans = by_key(INDIVIDUAL)
        self.assertEqual((plans["plus"].price_inr, plans["plus"].list_price_inr), (10_000, 12_500))
        self.assertEqual((plans["max"].price_inr, plans["max"].list_price_inr), (25_000, 50_000))

    def test_limits_grow_with_each_tier(self):
        basic, plus, top = (by_key(INDIVIDUAL)[key] for key in ("basic", "plus", "max"))
        for field in ("pages", "prompts", "credits", "price_inr"):
            with self.subTest(field=field):
                self.assertLess(getattr(basic, field), getattr(plus, field))
                self.assertLess(getattr(plus, field), getattr(top, field))

    def test_free_has_one_page_and_does_not_guess_the_rest(self):
        free = by_key(INDIVIDUAL)["free"]
        self.assertTrue(free.is_free)
        self.assertEqual(free.pages, 1)
        self.assertEqual((free.prompts, free.cadence, free.credits), (None, None, None))

    def test_a_struck_price_is_always_higher_than_the_price(self):
        for kind in (INDIVIDUAL, AGENCY):
            for plan in catalogue.plans_for(kind):
                if plan.list_price_inr is not None:
                    with self.subTest(plan=plan.key):
                        self.assertGreater(plan.list_price_inr, plan.price_inr)


class AgencyTests(SimpleTestCase):
    def test_agency_plans_match_the_sheet(self):
        plans = by_key(AGENCY)
        self.assertEqual(list(plans), ["agency_basic", "agency_plus", "agency_custom"])
        self.assertEqual((plans["agency_basic"].price_inr, plans["agency_basic"].brands), (10_000, 3))
        self.assertEqual((plans["agency_plus"].price_inr, plans["agency_plus"].brands), (25_000, 5))

    def test_agency_per_brand_limits_follow_the_same_ladder_tier(self):
        agency = by_key(AGENCY)["agency_plus"]
        plus = by_key(INDIVIDUAL)["plus"]
        for field in ("pages", "prompts", "cadence", "credits"):
            with self.subTest(field=field):
                self.assertEqual(getattr(agency, field), getattr(plus, field))

    def test_agency_does_not_inherit_the_ladders_struck_price(self):
        self.assertIsNone(by_key(AGENCY)["agency_plus"].list_price_inr)

    def test_custom_is_contact_sales_with_no_fixed_numbers(self):
        custom = by_key(AGENCY)["agency_custom"]
        self.assertTrue(custom.contact_sales)
        self.assertFalse(custom.is_free)
        self.assertIsNone(custom.price_inr)
        self.assertIsNone(custom.brands)

    def test_no_plan_key_is_shared_between_the_two_ladders(self):
        self.assertFalse(set(by_key(INDIVIDUAL)) & set(by_key(AGENCY)))


class CatalogueTests(SimpleTestCase):
    def test_work_email_is_required_for_brand_and_agency_only(self):
        self.assertFalse(catalogue.requires_work_email(INDIVIDUAL))
        self.assertTrue(catalogue.requires_work_email(BRAND))
        self.assertTrue(catalogue.requires_work_email(AGENCY))

    def test_the_payload_has_the_currency_period_and_every_plan(self):
        data = catalogue.catalogue_for(BRAND)
        self.assertEqual((data["kind"], data["currency"], data["period"]), (BRAND, "INR", "month"))
        self.assertTrue(data["requires_work_email"])
        self.assertEqual([p["key"] for p in data["plans"]], ["free", "basic", "plus", "brand_max"])

    def test_the_payload_never_carries_a_payment_product_id(self):
        for kind in catalogue.ACCOUNT_KINDS:
            for plan in catalogue.catalogue_for(kind)["plans"]:
                with self.subTest(kind=kind, plan=plan["key"]):
                    self.assertFalse([k for k in plan if "dodo" in k or "product" in k])

    def test_an_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            catalogue.plans_for("enterprise")
