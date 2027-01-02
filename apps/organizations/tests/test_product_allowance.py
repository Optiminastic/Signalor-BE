"""Products and services per plan: how many are found, and how many the owner may keep.

Run: python manage.py test apps.organizations.tests.test_product_allowance
"""

from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import AccountProfile, Subscription
from apps.accounts.plan_catalogue import plans_for
from apps.accounts.product_allowance import _BY_PLAN, product_allowance
from apps.analyzer.services import onboarding_profile as op
from apps.organizations.models import BrandProfile, Organization

OWNER = "owner@acme.example"


def products(count: int) -> dict:
    return {"products": [f"P{i}" for i in range(count)]}


class ProductAllowanceTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.example", owner_email=OWNER)
        self.profile = BrandProfile.objects.create(organization=self.org, canonical_facts=products(5))
        self.url = f"/api/organizations/{self.org.slug}/brand-profile/"

    def account(self, kind: str) -> None:
        AccountProfile.objects.update_or_create(email=OWNER, defaults={"account_type": kind})

    def plan(self, plan: str) -> None:
        Subscription.objects.update_or_create(
            email=OWNER,
            defaults={
                "plan": plan,
                "status": Subscription.Status.ACTIVE,
                "current_period_end": timezone.now() + timedelta(days=30),
            },
        )

    def save(self, facts) -> int:
        body = {"email": OWNER, "canonical_facts": facts}
        return self.client.patch(self.url, body, content_type="application/json").status_code

    def test_each_kind_of_account_and_plan(self):
        ladder = {"basic": (5, 5), "plus": (8, None), "max": (10, None)}
        agency = {"agency_basic": (8, None), "agency_plus": (10, None)}
        for kind, plans in (("individual", ladder), ("brand", ladder), ("agency", agency)):
            self.account(kind)
            for plan, (found, most) in plans.items():
                with self.subTest(kind=kind, plan=plan):
                    self.plan(plan)
                    self.assertEqual(product_allowance(OWNER), {"found": found, "max": most})

    def test_without_a_plan_it_is_the_first_plan_of_that_kind(self):
        self.assertEqual(product_allowance(OWNER)["max"], 5)
        self.account("agency")
        self.assertEqual(product_allowance(OWNER), {"found": 8, "max": None})

    def test_basic_cannot_save_a_sixth_product(self):
        self.assertEqual(self.save(products(6)), 400)
        self.assertEqual(self.save({"product_links": {f"P{i}": "https://a.example" for i in range(6)}}), 400)
        self.assertEqual(self.save(products(5)), 200)

    def test_plus_can_add_more(self):
        self.plan("plus")
        self.assertEqual(self.save(products(12)), 200)

    def test_a_longer_list_from_before_can_stay_but_not_grow(self):
        BrandProfile.objects.filter(pk=self.profile.pk).update(canonical_facts=products(8))
        self.assertEqual(self.save(products(8)), 200)
        self.assertEqual(self.save(products(9)), 400)

    def test_the_profile_tells_the_form_what_is_allowed(self):
        data = self.client.get(self.url, {"email": OWNER}).json()
        self.assertEqual(data["product_allowance"], {"found": 5, "max": 5})

    def test_reading_the_site_asks_for_the_plans_number(self):
        self.plan("max")
        draft = op.DraftProfile(products=[f"P{i}" for i in range(20)])
        with (
            mock.patch.object(op, "read_site", return_value=[{"url": self.org.url, "text": "Acme"}]),
            mock.patch.object(op, "search_results", return_value=[]),
            mock.patch("core.llm.structured.ask_structured", return_value=draft) as ask,
        ):
            sections, _ = op._read_sources(self.org, "Acme", self.org.url)
        self.assertEqual(len(sections["canonical_facts"]["products"]), 10)
        self.assertIn("The first 10 together", ask.call_args.args[0])

    def test_every_plan_on_sale_has_its_own_number(self):
        """A plan missing here would quietly get the smallest number, with nothing to add."""
        paid = {p.key for kind in ("individual", "brand", "agency") for p in plans_for(kind) if p.price_inr}
        self.assertEqual(paid - set(_BY_PLAN), set())
