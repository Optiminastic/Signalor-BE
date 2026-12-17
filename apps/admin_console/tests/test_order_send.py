"""Customer backlink orders reach a vendor only when staff send them, and only once."""

from unittest import mock

from django.urls import reverse
from rest_framework.test import APIClient

from apps.admin_console.models import AdminAuditLog
from apps.admin_console.services import order_send
from apps.analyzer.models.backlinks import BacklinkOrder, BacklinkProduct, BacklinkProvider
from apps.integrations.services.backlink_providers import OrderResult

from .test_console import _ConsoleTestCase

SVC = "apps.admin_console.services.order_send"


class OrderSendTests(_ConsoleTestCase):
    def setUp(self):
        super().setUp()
        self.vendor = BacklinkProvider.objects.create(slug="fatjoe", display_name="FatJoe")
        product = BacklinkProduct.objects.create(provider=self.vendor, sku="fj-1", domain="blog.com")
        self.order = BacklinkOrder.objects.create(
            provider=self.vendor,
            product=product,
            user_email="c@acme.com",
            target_url="https://acme.com/shoes",
            anchor_text="shoes",
            status="queued",
            price_cents=9900,
        )

    def url(self, name, **kw):
        return reverse(f"admin_console:{name}", kwargs={"slug": "fatjoe", **kw})

    def send(self, result=None, error=None):
        client = mock.Mock()
        client.place_order.side_effect = error
        client.place_order.return_value = result
        with mock.patch("apps.integrations.services.backlink_providers.get_client", return_value=client):
            res = self.client.post(self.url("vendor-order-send", pk=self.order.id))
        return res, client

    def test_staff_only(self):
        anon = APIClient()
        self.assertEqual(anon.get(self.url("vendor-orders")).status_code, 401)
        self.assertEqual(anon.post(self.url("vendor-order-send", pk=self.order.id)).status_code, 401)

    def test_waiting_order_is_listed_and_sent_once(self):
        listed = self.client.get(self.url("vendor-orders")).json()["orders"]
        self.assertEqual([(o["id"], o["state"]) for o in listed], [(self.order.id, "ready")])
        res, client = self.send(OrderResult(provider_order_id="FJ-9", status="in_progress"))
        self.assertEqual(res.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual((self.order.provider_order_id, self.order.status), ("FJ-9", "in_progress"))
        again, client2 = self.send(OrderResult(provider_order_id="FJ-10", status="queued"))
        self.assertEqual(again.status_code, 400)
        client2.place_order.assert_not_called()
        self.assertTrue(AdminAuditLog.objects.filter(action="backlink_order_sent").exists())

    def test_a_failed_send_is_held_until_staff_record_the_outcome(self):
        res, _ = self.send(error=TimeoutError("vendor timed out"))
        self.assertEqual(res.json()["state"], "unclear")
        retry, client = self.send(OrderResult(provider_order_id="FJ-1", status="queued"))
        self.assertEqual(retry.status_code, 400)
        client.place_order.assert_not_called()
        both = self.client.post(self.url("vendor-order-outcome", pk=self.order.id), {}, format="json")
        self.assertEqual(both.status_code, 400)
        ok = self.client.post(
            self.url("vendor-order-outcome", pk=self.order.id), {"provider_order_id": "FJ-7"}, format="json"
        )
        self.assertEqual(ok.json()["state"], "sent")

    def test_not_placed_lets_staff_send_again(self):
        self.send(error=RuntimeError("500"))
        self.client.post(
            self.url("vendor-order-outcome", pk=self.order.id), {"not_placed": True}, format="json"
        )
        res, client = self.send(OrderResult(provider_order_id="FJ-2", status="queued"))
        self.assertEqual(res.json()["state"], "sent")
        client.place_order.assert_called_once()

    def test_another_vendors_order_cant_be_sent_from_here(self):
        other = BacklinkProvider.objects.create(slug="budget_links", display_name="BL")
        self.order.provider = other
        self.order.save(update_fields=["provider"])
        res, client = self.send(OrderResult(provider_order_id="X", status="queued"))
        self.assertEqual(res.status_code, 404)
        client.place_order.assert_not_called()

    def test_vendor_without_api_is_sent_by_work_request(self):
        with mock.patch(f"{SVC}.has_integration", return_value=False):
            self.assertEqual(order_send.waiting_orders("fatjoe"), [])

    def test_any_vendor_can_be_switched_on_and_off(self):
        manual = BacklinkProvider.objects.create(slug="instalink", display_name="InstaLink", is_enabled=False)
        url = reverse("admin_console:vendor-switch", kwargs={"slug": "instalink"})
        self.assertEqual(self.client.put(url, {"enabled": True}, format="json").json()["enabled"], True)
        manual.refresh_from_db()
        self.assertTrue(manual.is_enabled)
        self.assertTrue(AdminAuditLog.objects.filter(action="backlink_vendor_on").exists())
        self.assertEqual(APIClient().put(url, {"enabled": False}, format="json").status_code, 401)


class CheckoutNeverCallsVendorTests(_ConsoleTestCase):
    def test_old_checkout_paths_do_not_place_vendor_orders(self):
        import inspect

        from apps.analyzer.views import backlinks

        self.assertNotIn("place_order(", inspect.getsource(backlinks))
