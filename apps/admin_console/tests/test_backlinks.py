"""Backlinks: vendors, domains per vendor with cost and price, orders, export."""

from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.admin_console.services.tokens import issue_token
from apps.analyzer.models.backlinks import BacklinkOrder, BacklinkProduct, BacklinkProvider

S = BacklinkOrder.Status


class BacklinksTests(TestCase):
    def setUp(self):
        staff = User.objects.create_user(username="ops", email="ops@optiminastic.com", password="x" * 12, is_staff=True)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")
        self.fatjoe = BacklinkProvider.objects.create(slug="fatjoe", display_name="FATJOE")
        self.budget = BacklinkProvider.objects.create(slug="budget_links", display_name="BudgetLinks", is_enabled=False)
        self.techblog = self._domain(self.fatjoe, "techblog.com", 10000, 15000, da=60, lead=7)
        self.newsy = self._domain(self.fatjoe, "newsy.io", 20000, 22000, da=40)
        self.cheap = self._domain(self.budget, "cheap.net", 2000, 4500, link_type="citation")

    def _domain(self, vendor, domain, wholesale, retail, *, da=None, lead=7, link_type="guest_post"):
        return BacklinkProduct.objects.create(
            provider=vendor,
            sku=domain,
            domain=domain,
            link_type=link_type,
            domain_authority=da,
            wholesale_price_cents=wholesale,
            retail_price_cents=retail,
            currency="USD",
            lead_time_days=lead,
        )

    def _order(self, product, status, *, ago=timedelta(days=1), ordered_ago=None):
        o = BacklinkOrder.objects.create(
            provider=product.provider,
            product=product,
            user_email="buyer@acme.com",
            target_url="https://acme.com",
            anchor_text="acme",
            status=status,
            price_cents=product.retail_price_cents,
            currency=product.currency,
            ordered_at=timezone.now() - (ordered_ago or ago),
        )
        BacklinkOrder.objects.filter(pk=o.pk).update(created_at=timezone.now() - ago)
        return o

    def test_needs_a_console_token(self):
        for name in ("admin_console:backlinks", "admin_console:backlink-domains"):
            self.assertIn(APIClient().get(reverse(name)).status_code, (401, 403))

    def test_customer_accounts_are_refused(self):
        user = User.objects.create_user(username="cust", email="c@acme.com", password="x" * 12)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(user)}")
        self.assertIn(c.get(reverse("admin_console:backlinks")).status_code, (401, 403))

    def test_vendor_totals_count_only_orders_that_paid_the_vendor(self):
        self._order(self.techblog, S.DELIVERED)
        self._order(self.techblog, S.QUEUED)
        self._order(self.newsy, S.REFUNDED)
        self._order(self.newsy, S.PENDING_PAYMENT)
        self._order(self.techblog, S.DELIVERED, ago=timedelta(days=200))  # outside 90d
        data = self.client.get(reverse("admin_console:backlinks"), {"days": 90}).json()
        fatjoe = next(v for v in data["vendors"] if v["slug"] == "fatjoe")
        self.assertEqual((fatjoe["domains"], fatjoe["orders"], fatjoe["paid_orders"]), (2, 4, 2))
        self.assertEqual((fatjoe["wholesale_min"], fatjoe["wholesale_max"]), (100.0, 200.0))
        # 2 x $150 revenue, 2 x $100 est. cost, at 0.79 USD->GBP.
        self.assertAlmostEqual(fatjoe["revenue_gbp"], 237.0)
        self.assertAlmostEqual(fatjoe["spend_gbp"], 158.0)
        self.assertAlmostEqual(fatjoe["margin_pct"], 33.3)
        budget = next(v for v in data["vendors"] if v["slug"] == "budget_links")
        self.assertFalse(budget["enabled"])
        self.assertEqual(data["totals"]["domains"], 3)
        self.assertEqual(len(data["recent_orders"]), 4)

    def test_open_order_past_lead_time_is_stuck(self):
        self._order(self.techblog, S.IN_PROGRESS, ago=timedelta(days=20))  # 7d lead + 7d grace
        self._order(self.newsy, S.QUEUED, ago=timedelta(days=3))
        self._order(self.newsy, S.DELIVERED, ago=timedelta(days=30))
        data = self.client.get(reverse("admin_console:backlinks")).json()
        self.assertEqual(data["totals"]["open_orders"], 2)
        self.assertEqual([o["domain"] for o in data["stuck"]], ["techblog.com"])

    def test_bad_window_is_rejected(self):
        self.assertEqual(self.client.get(reverse("admin_console:backlinks"), {"days": 7}).status_code, 400)

    def test_domains_filter_sort_and_margin(self):
        self._order(self.techblog, S.DELIVERED)
        url = reverse("admin_console:backlink-domains")
        rows = self.client.get(url, {"vendor": "fatjoe"}).json()["results"]
        self.assertEqual([r["domain"] for r in rows], ["techblog.com", "newsy.io"])  # by margin desc
        self.assertEqual((rows[0]["margin"], rows[0]["margin_pct"], rows[0]["orders"]), (50.0, 33.3, 1))
        rows = self.client.get(url, {"sort": "wholesale", "order": "asc"}).json()["results"]
        self.assertEqual(rows[0]["domain"], "cheap.net")
        data = self.client.get(url, {"q": "NEWS", "link_type": "guest_post"}).json()
        self.assertEqual((data["count"], data["results"][0]["domain"]), (1, "newsy.io"))
        self.assertEqual({v["slug"] for v in data["vendors"]}, {"fatjoe", "budget_links"})

    def test_domains_are_paginated(self):
        data = self.client.get(reverse("admin_console:backlink-domains"), {"page_size": 2, "page": 2}).json()
        self.assertEqual((data["count"], len(data["results"])), (3, 1))

    def test_csv_export(self):
        res = self.client.get(reverse("admin_console:export", kwargs={"dataset": "backlinks"}), {"vendor": "budget_links"})
        self.assertEqual(res.status_code, 200)
        body = b"".join(res.streaming_content).decode() if res.streaming else res.content.decode()
        lines = [line for line in body.splitlines() if line]
        self.assertTrue(lines[0].startswith("vendor,domain"))
        self.assertEqual(len(lines), 2)
        self.assertIn("cheap.net", lines[1])
