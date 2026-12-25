"""The agent's view of the brand's own integrations, and of its store data."""

from __future__ import annotations

from datetime import date

from apps.integrations.models import Integration, ShopifyDataSnapshot
from apps.integrations.serializers import IntegrationSerializer, public_metadata

from ..services.agent import integration_tools, policy
from .test_chat import ChatTestCase

P = Integration.Provider


class IntegrationToolTests(ChatTestCase):
    def connect(self, provider, metadata=None):
        return Integration.objects.create(
            organization=self.program.organization, provider=provider, is_active=True, metadata=metadata or {}
        )

    def rows(self):
        result = integration_tools.get_integrations(self.program, {})
        return {row["tool"]: row for row in result.data["integrations"]}, result

    def test_routines_can_read_them_too(self):
        for name in ("get_integrations", "get_store_data"):
            self.assertIn(name, policy.CHAT.allowed_names())
            self.assertIn(name, policy.ROUTINE.allowed_names())

    def test_nothing_connected_says_where_to_connect(self):
        rows, result = self.rows()
        self.assertFalse(rows["Google Analytics"]["connected"])
        self.assertIn("Integrations", rows["Shopify"]["connect_on"])
        self.assertIsNone(result.prompt)

    def test_a_sign_in_with_no_property_is_reported_as_a_problem(self):
        self.connect(P.GOOGLE_ANALYTICS)
        rows, result = self.rows()
        self.assertTrue(rows["Google Analytics"]["connected"])
        self.assertIn("no property is chosen", rows["Google Analytics"]["problem"])
        self.assertEqual((result.prompt["kind"], result.prompt["key"]), ("shortcut", "integrations"))

    def test_a_bound_property_is_named(self):
        self.connect(P.GOOGLE_SEARCH_CONSOLE, {"site_url": "sc-domain:acme.com"})
        rows, result = self.rows()
        self.assertEqual(rows["Google Search Console"]["reads_from"], "sc-domain:acme.com")
        self.assertNotIn("problem", rows["Google Search Console"])
        self.assertEqual(rows["Google Search Console"]["last_sync"], "not synced yet")
        self.assertIsNone(result.prompt)

    def test_another_brands_connection_is_never_shown(self):
        Integration.objects.create(
            organization=self.other_org,
            provider=P.SHOPIFY,
            is_active=True,
            metadata={"shop_domain": "x.myshopify.com"},
        )
        rows, _ = self.rows()
        self.assertFalse(rows["Shopify"]["connected"])

    def test_secrets_in_metadata_never_reach_the_agent(self):
        self.connect(P.SHOPIFY, {"shop_domain": "a.myshopify.com", "signalor_hmac_secret": "s3cr3t"})
        _, result = self.rows()
        self.assertNotIn("s3cr3t", str(result.data))

    def test_store_data_needs_a_connected_store(self):
        result = integration_tools.get_store_data(self.program, {})
        self.assertFalse(result.ok)
        self.assertIn("No store or site is connected", result.message)

    def test_store_data_waits_for_the_first_sync(self):
        self.connect(P.SHOPIFY, {"shop_domain": "a.myshopify.com"})
        result = integration_tools.get_store_data(self.program, {})
        self.assertFalse(result.ok)
        self.assertIn("has not synced yet", result.message)

    def test_store_data_returns_the_latest_figures(self):
        shop = self.connect(P.SHOPIFY, {"shop_name": "Acme", "shop_domain": "a.myshopify.com"})
        ShopifyDataSnapshot.objects.create(
            integration=shop,
            date_start=date(2026, 11, 25),
            date_end=date(2026, 12, 25),
            total_orders=42,
            total_revenue="1234.50",
            average_order_value="29.39",
            total_customers=30,
            top_products=[{"title": "Widget", "orders": 9}],
            sync_status="complete",
        )
        result = integration_tools.get_store_data(self.program, {})
        self.assertTrue(result.ok)
        self.assertEqual((result.data["platform"], result.data["store"]), ("Shopify", "Acme"))
        self.assertEqual((result.data["orders"], result.data["revenue"]), (42, 1234.5))


class PublicMetadataTests(ChatTestCase):
    def test_the_api_leaves_out_secret_values(self):
        metadata = {
            "shop_domain": "a.myshopify.com",
            "signalor_hmac_secret": "s3cr3t",
            "storefront_password": "pw",
            "access_token_hint": "abcd",
        }
        self.assertEqual(public_metadata(metadata), {"shop_domain": "a.myshopify.com"})
        row = Integration.objects.create(
            organization=self.program.organization, provider=P.SHOPIFY, is_active=True, metadata=metadata
        )
        self.assertEqual(IntegrationSerializer(row).data["metadata"], {"shop_domain": "a.myshopify.com"})
