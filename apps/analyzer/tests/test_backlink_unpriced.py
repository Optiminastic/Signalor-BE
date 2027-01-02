"""Domains added in the admin console without a customer price (stored as 0)
are kept for the team but must never be listed to customers or ordered."""

from django.test import TestCase

from apps.analyzer.models import AnalysisRun
from apps.analyzer.models.backlinks import BacklinkOrder, BacklinkProduct, BacklinkProvider


class UnpricedDomainsAreNotSoldTests(TestCase):
    def setUp(self):
        self.run = AnalysisRun.objects.create(url="https://acme.com", email="owner@acme.com", slug="acme-run")
        vendor = BacklinkProvider.objects.create(slug="fatjoe", display_name="FATJOE", is_enabled=True)
        self.priced = BacklinkProduct.objects.create(
            provider=vendor, sku="a", domain="priced.com", retail_price_cents=5000
        )
        self.unpriced = BacklinkProduct.objects.create(
            provider=vendor, sku="b", domain="unpriced.com", retail_price_cents=0
        )

    def test_catalog_lists_only_priced_domains(self):
        res = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/backlinks/catalog/")
        self.assertEqual(res.status_code, 200, res.content)
        domains = [p["domain"] for p in res.json()["products"]]
        self.assertIn("priced.com", domains)
        self.assertNotIn("unpriced.com", domains)

    def test_reading_the_catalog_never_adds_sample_sites(self):
        BacklinkProduct.objects.all().delete()
        res = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/backlinks/catalog/")
        self.assertEqual(res.json()["products"], [])
        self.assertFalse(BacklinkProduct.objects.exists())
        self.assertEqual(BacklinkProvider.objects.count(), 1)

    def test_an_unpriced_domain_cannot_be_ordered(self):
        res = self.client.post(
            f"/api/analyzer/runs/s/{self.run.slug}/backlinks/orders/",
            {
                "product_id": self.unpriced.id,
                "target_url": "https://acme.com/page",
                "anchor_text": "acme",
                "user_email": "owner@acme.com",
            },
            content_type="application/json",
        )
        self.assertIn(res.status_code, (403, 404), res.content)
        self.assertFalse(BacklinkOrder.objects.filter(product=self.unpriced).exists())


class SwitchedOffVendorIsNotSoldTests(TestCase):
    """A vendor switched off in the admin console is hidden from customers and can't be
    ordered, even from a catalog page that was loaded before the switch."""

    def setUp(self):
        self.run = AnalysisRun.objects.create(url="https://acme.com", email="owner@acme.com", slug="acme-run")
        self.vendor = BacklinkProvider.objects.create(slug="fatjoe", display_name="FATJOE", is_enabled=True)
        self.product = BacklinkProduct.objects.create(
            provider=self.vendor, sku="a", domain="priced.com", retail_price_cents=5000
        )

    def _order(self):
        return self.client.post(
            f"/api/analyzer/runs/s/{self.run.slug}/backlinks/orders/",
            {
                "product_id": self.product.id,
                "target_url": "https://acme.com/page",
                "anchor_text": "acme",
                "user_email": "owner@acme.com",
            },
            content_type="application/json",
        )

    def test_a_switched_off_vendor_cannot_be_ordered(self):
        self.vendor.is_enabled = False
        self.vendor.save(update_fields=["is_enabled"])
        res = self._order()
        self.assertIn(res.status_code, (403, 404), res.content)
        self.assertFalse(BacklinkOrder.objects.filter(product=self.product).exists())

    def test_a_switched_on_vendor_can_still_be_ordered(self):
        res = self._order()
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(BacklinkOrder.objects.filter(product=self.product).exists())
