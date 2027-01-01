"""
The work-email rule and GET /api/payments/plans/.

Run: python manage.py test apps.accounts.tests_plans_endpoint --settings=config.settings.test
"""

from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from core.auth.jwt import VerifiedUser

from .models import AccountProfile
from .plan_views import account_kind
from .work_email import email_domain, is_work_email

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
URL = "/api/payments/plans/"
WORK = "owner@acme-brand.com"
PERSONAL = "someone@gmail.com"


def as_user(email):
    return patch(
        "rest_framework.request.Request.user",
        new_callable=lambda: property(lambda _self: VerifiedUser(email=email)),
    )


class WorkEmailTests(SimpleTestCase):
    def test_a_company_address_is_a_work_email(self):
        self.assertTrue(is_work_email("sam@acme-brand.com"))
        self.assertTrue(is_work_email("  Sam@Acme-Brand.COM "))

    def test_free_mail_is_not(self):
        for address in ("a@gmail.com", "a@Yahoo.com", "a@outlook.com", "a@icloud.com", "a@proton.me"):
            with self.subTest(address=address):
                self.assertFalse(is_work_email(address))

    def test_a_throwaway_address_is_not(self):
        self.assertFalse(is_work_email("a@mailinator.com"))

    def test_a_malformed_or_empty_address_is_not(self):
        for address in ("", None, "no-at-sign", "two@@signs.com", "a@nodot", "a@b@c.com"):
            with self.subTest(address=address):
                self.assertFalse(is_work_email(address))

    def test_the_domain_is_lower_cased_and_empty_when_there_is_none(self):
        self.assertEqual(email_domain("Sam@ACME.com"), "acme.com")
        self.assertEqual(email_domain("nope"), "")


class AccountKindTests(TestCase):
    def test_a_personal_address_is_an_individual(self):
        self.assertEqual(account_kind(PERSONAL), "individual")

    def test_a_work_address_is_a_brand(self):
        self.assertEqual(account_kind(WORK), "brand")

    def test_an_agency_profile_is_an_agency_even_with_free_mail(self):
        AccountProfile.objects.create(email=PERSONAL, account_type=AccountProfile.AccountType.AGENCY)
        self.assertEqual(account_kind(PERSONAL), "agency")


@override_settings(CACHES=LOCMEM)
class PlanCatalogueEndpointTests(TestCase):
    def setUp(self):
        cache.clear()

    def get(self, caller, **params):
        with as_user(caller):
            return self.client.get(URL, params)

    def test_an_unverified_caller_is_refused(self):
        self.assertEqual(self.client.get(URL).status_code, 401)

    def test_an_individual_sees_the_ladder_without_a_work_email_rule(self):
        body = self.get(PERSONAL).json()
        self.assertEqual(body["kind"], "individual")
        self.assertFalse(body["requires_work_email"])
        self.assertEqual([p["key"] for p in body["plans"]], ["free", "basic", "plus", "max"])

    def test_a_brand_sees_its_own_max_with_the_work_email_rule(self):
        body = self.get(WORK).json()
        self.assertEqual(body["kind"], "brand")
        self.assertTrue(body["requires_work_email"])
        self.assertEqual([p["key"] for p in body["plans"]], ["free", "basic", "plus", "brand_max"])
        self.assertEqual(body["plans"][-1]["price_inr"], 250_000)

    def test_an_account_that_chose_individual_keeps_the_individual_plans_on_a_work_email(self):
        AccountProfile.objects.create(email=WORK, account_type=AccountProfile.AccountType.INDIVIDUAL)
        body = self.get(WORK).json()
        self.assertEqual(body["kind"], "individual")
        self.assertEqual([p["key"] for p in body["plans"]], ["free", "basic", "plus", "max"])

    def test_an_agency_sees_the_agency_plans(self):
        AccountProfile.objects.create(email=WORK, account_type=AccountProfile.AccountType.AGENCY)
        body = self.get(WORK).json()
        self.assertEqual(body["kind"], "agency")
        self.assertEqual([p["key"] for p in body["plans"]], ["agency_basic", "agency_plus", "agency_custom"])
        self.assertTrue(body["plans"][-1]["contact_sales"])

    def test_the_caller_cannot_ask_for_another_kind(self):
        for param in ({"kind": "agency"}, {"account_type": "agency"}, {"email": WORK}):
            with self.subTest(param=param):
                self.assertEqual(self.get(PERSONAL, **param).json()["kind"], "individual")

    def test_the_response_carries_no_payment_product_id(self):
        body = self.get(WORK).json()
        self.assertNotIn("dodo", str(body).lower())
        self.assertNotIn("product", str(body).lower())
