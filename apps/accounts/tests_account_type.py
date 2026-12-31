"""Sign-up picks one of three account types; brand and agency need a work email."""

from django.test import TestCase

from apps.accounts import plan_catalogue
from apps.accounts.models import AccountProfile
from apps.accounts.plan_views import account_kind
from apps.accounts.subscription_utils import SELF_SERVE_ACCOUNT_TYPES, get_account_type
from apps.analyzer.tests.auth_helpers import as_verified

WORK = "owner@acme-brands.com"
PERSONAL = "someone@gmail.com"


class AccountTypeSignupTests(TestCase):
    def _set(self, email, account_type, **extra):
        with as_verified(email):
            return self.client.post(
                "/api/account/type/",
                {"email": email, "account_type": account_type, **extra},
                content_type="application/json",
            )

    def test_individual_can_use_a_personal_email(self):
        resp = self._set(PERSONAL, "individual")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(get_account_type(PERSONAL), "individual")

    def test_brand_with_a_work_email_is_saved_with_company_and_role(self):
        resp = self._set(WORK, "brand", agency_name="Acme Brands", role="Founder / CEO")
        self.assertEqual(resp.status_code, 200, resp.content)
        profile = AccountProfile.objects.get(email=WORK)
        self.assertEqual(profile.account_type, "brand")
        self.assertEqual(profile.agency_name, "Acme Brands")
        self.assertEqual(profile.role, "Founder / CEO")

    def test_brand_with_a_personal_email_is_refused(self):
        resp = self._set(PERSONAL, "brand", agency_name="Acme", role="Founder / CEO")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Brand accounts require a work email", resp.json()["error"])
        self.assertFalse(AccountProfile.objects.filter(email=PERSONAL, account_type="brand").exists())

    def test_agency_with_a_personal_email_is_still_refused(self):
        resp = self._set(PERSONAL, "agency")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Agency accounts require a work email", resp.json()["error"])

    def test_unknown_type_is_refused(self):
        self.assertEqual(self._set(WORK, "enterprise").status_code, 400)


class BrandAccountBehaviourTests(TestCase):
    def test_brand_is_on_the_brand_plan_ladder(self):
        AccountProfile.objects.create(email=WORK, account_type="brand")
        self.assertEqual(account_kind(WORK), plan_catalogue.BRAND)

    def test_individual_with_a_personal_email_stays_on_the_individual_ladder(self):
        self.assertEqual(account_kind(PERSONAL), plan_catalogue.INDIVIDUAL)

    def test_brand_gets_the_free_analysis_like_an_individual_but_agency_does_not(self):
        self.assertEqual(SELF_SERVE_ACCOUNT_TYPES, {"individual", "brand"})
