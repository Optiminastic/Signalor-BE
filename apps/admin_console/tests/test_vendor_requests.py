"""Vendor work requests: staff create/review, the vendor's private link, link checks, activity log."""

from datetime import timedelta
from unittest import mock

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.admin_console.models import (
    AuditRecordImmutableError,
    VendorActivity,
    VendorWorkItem,
    VendorWorkRequest,
)
from apps.admin_console.services import vendor_requests as svc
from apps.analyzer.models.backlinks import BacklinkOrder, BacklinkProduct, BacklinkProvider

from .test_console import _ConsoleTestCase

PAGE_WITH_LINK = '<p>Read <a href="https://acme.com/shoes/">great shoes</a></p>'
PAGE_NOFOLLOW = '<p><a rel="nofollow sponsored" href="https://www.acme.com/shoes">x</a></p>'


class VendorRequestTests(_ConsoleTestCase):
    def setUp(self):
        super().setUp()
        self.vendor = BacklinkProvider.objects.create(slug="gp", display_name="GP Sites")
        self.other = BacklinkProvider.objects.create(slug="other", display_name="Other")
        self.product = BacklinkProduct.objects.create(
            provider=self.vendor, sku="blog", domain="blog.com", do_follow=True
        )
        self.orders = [self._order(self.vendor, self.product) for _ in range(2)]
        other_product = BacklinkProduct.objects.create(provider=self.other, sku="x", domain="x.com")
        self.other_order = self._order(self.other, other_product)
        self.public = APIClient()

    def _order(self, vendor, product, status="queued"):
        return BacklinkOrder.objects.create(
            provider=vendor,
            product=product,
            user_email="c@acme.com",
            target_url="https://acme.com/shoes",
            anchor_text="great shoes",
            status=status,
            price_cents=9900,
        )

    def _create(self, order_ids=None, **extra):
        res = self.client.post(
            reverse("admin_console:vendor-requests", kwargs={"slug": "gp"}),
            {"order_ids": order_ids or [o.id for o in self.orders], **extra},
            format="json",
        )
        return res

    def _token(self, link):
        self.assertIn("/vendor-request#", link)
        return link.split("#", 1)[1]

    def _vendor_get(self, token):
        return self.public.get(reverse("vendor_requests:request"), HTTP_X_VENDOR_TOKEN=token)

    def _vendor_post(self, token, item_id, body):
        url = reverse("vendor_requests:item", kwargs={"item_id": item_id})
        with mock.patch.object(svc, "start_check"):
            return self.public.post(url, body, format="json", HTTP_X_VENDOR_TOKEN=token)

    def test_staff_only(self):
        anon = APIClient()
        self.assertEqual(
            anon.get(reverse("admin_console:vendor-requests", kwargs={"slug": "gp"})).status_code, 401
        )
        self.assertEqual(
            anon.post(reverse("admin_console:vendor-requests", kwargs={"slug": "gp"}), {}).status_code, 401
        )

    def test_create_lists_and_shows_link_once(self):
        res = self._create(message="Please add links", due_on="2027-01-10")
        self.assertEqual(res.status_code, 201, res.content)
        link = res.json()["link"]
        self.assertIn("/vendor-request#", link)
        req = VendorWorkRequest.objects.get()
        self.assertNotIn(self._token(link), req.token_hash)  # only the hash is stored
        listing = self.client.get(reverse("admin_console:vendor-requests", kwargs={"slug": "gp"})).json()
        self.assertEqual(listing["requests"][0]["counts"]["total"], 2)
        self.assertEqual(listing["open_orders"], [])  # both now in an open request
        self.assertTrue(VendorActivity.objects.filter(action="request_sent").exists())

    def test_cannot_request_other_vendors_or_busy_orders(self):
        self.assertEqual(self._create([self.other_order.id]).status_code, 400)
        self.assertEqual(self._create().status_code, 201)
        self.assertEqual(self._create().status_code, 400)  # already in an open request

    def test_email_sent_and_logged(self):
        res = self._create(contact_email="ops@gp.com", send_email=True)
        self.assertTrue(res.json()["emailed"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(res.json()["link"], mail.outbox[0].body)
        self.assertTrue(VendorActivity.objects.filter(action="email_sent").exists())

    def test_email_failure_still_returns_link(self):
        with mock.patch.object(svc, "send_mail", return_value=0):
            res = self._create(contact_email="ops@gp.com", send_email=True)
        self.assertFalse(res.json()["emailed"])
        self.assertTrue(res.json()["link"])
        self.assertTrue(VendorActivity.objects.filter(action="email_failed").exists())

    def test_vendor_view_hides_prices_and_customer(self):
        token = self._token(self._create().json()["link"])
        res = self._vendor_get(token)
        self.assertEqual(res.status_code, 200)
        text = res.content.decode()
        self.assertNotIn("c@acme.com", text)
        self.assertNotIn("9900", text)
        self.assertEqual(len(res.json()["items"]), 2)
        self.assertTrue(VendorActivity.objects.filter(action="link_opened").exists())

    def test_bad_expired_cancelled_and_replaced_links_are_404(self):
        self.assertEqual(self._vendor_get("nope").status_code, 404)
        self.assertEqual(self.public.get(reverse("vendor_requests:request")).status_code, 404)  # no header
        created = self._create().json()
        token = self._token(created["link"])
        VendorWorkRequest.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self._vendor_get(token).status_code, 404)
        VendorWorkRequest.objects.update(expires_at=timezone.now() + timedelta(days=1))
        fresh = self.client.post(
            reverse("admin_console:vendor-request-new-link", kwargs={"slug": "gp", "pk": created["id"]}),
            {},
            format="json",
        ).json()
        self.assertEqual(self._vendor_get(token).status_code, 404)  # old link stopped working
        new_token = self._token(fresh["link"])
        self.assertEqual(self._vendor_get(new_token).status_code, 200)
        self.client.post(
            reverse("admin_console:vendor-request-cancel", kwargs={"slug": "gp", "pk": created["id"]})
        )
        self.assertEqual(self._vendor_get(new_token).status_code, 404)

    def test_link_cannot_touch_another_requests_rows(self):
        token = self._token(self._create([self.orders[0].id]).json()["link"])
        self._create([self.orders[1].id])
        foreign = VendorWorkItem.objects.get(order=self.orders[1])
        res = self._vendor_post(token, foreign.id, {"vendor_status": "in_progress"})
        self.assertEqual(res.status_code, 404)

    def test_vendor_validation(self):
        token = self._token(self._create().json()["link"])
        item = VendorWorkItem.objects.first()
        cases = [
            {"vendor_status": "published"},  # no link
            {"vendor_status": "published", "live_url": "https://elsewhere.com/post"},  # wrong domain
            {"vendor_status": "cannot_do"},  # no reason
            {"vendor_status": "published", "live_url": "javascript:alert(1)"},
        ]
        for body in cases:
            self.assertEqual(self._vendor_post(token, item.id, body).status_code, 400, body)

    def test_full_flow_check_review_deliver_and_close(self):
        created = self._create().json()
        token = self._token(created["link"])
        a, b = VendorWorkItem.objects.order_by("id")
        res = self._vendor_post(
            token, a.id, {"vendor_status": "published", "live_url": "https://www.blog.com/post-1"}
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["check_status"], "checking")
        with mock.patch.object(svc, "_fetch", return_value=PAGE_WITH_LINK):
            svc.check_item(a.id)
        a.refresh_from_db()
        self.assertEqual(a.check_status, "found")
        self.orders[0].refresh_from_db()
        self.assertEqual(self.orders[0].status, "queued")  # not delivered until staff approve

        review = reverse(
            "admin_console:vendor-item-review", kwargs={"slug": "gp", "pk": created["id"], "item_id": a.id}
        )
        self.assertEqual(
            self.client.post(review, {"decision": "send_back"}, format="json").status_code, 400
        )  # needs a note
        self.client.post(review, {"decision": "approve"}, format="json")
        self.orders[0].refresh_from_db()
        self.assertEqual(self.orders[0].status, "delivered")
        self.assertEqual(self.orders[0].proof_url, "https://www.blog.com/post-1")
        self.assertEqual(
            self._vendor_post(token, a.id, {"vendor_status": "in_progress"}).status_code, 400
        )  # locked

        self._vendor_post(token, b.id, {"vendor_status": "cannot_do", "vendor_note": "Site paused"})
        review_b = reverse(
            "admin_console:vendor-item-review", kwargs={"slug": "gp", "pk": created["id"], "item_id": b.id}
        )
        self.client.post(review_b, {"decision": "send_back", "note": "Try another post"}, format="json")
        self.assertEqual(self._vendor_get(token).json()["items"][1]["review_note"], "Try another post")
        self._vendor_post(token, b.id, {"vendor_status": "published", "live_url": "https://blog.com/p2"})
        b.refresh_from_db()
        self.assertEqual(b.review, "pending")  # back with staff
        self.client.post(review_b, {"decision": "approve"}, format="json")
        req = VendorWorkRequest.objects.get()
        self.assertEqual(req.status, "closed")
        actions = set(VendorActivity.objects.values_list("action", flat=True))
        self.assertTrue(
            {"item_updated", "link_checked", "item_approved", "item_sent_back", "request_closed"} <= actions
        )

    def test_activity_endpoint_and_append_only(self):
        self._create()
        res = self.client.get(reverse("admin_console:vendor-activity", kwargs={"slug": "gp"}))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["results"][0]["action"], "request_sent")
        row = VendorActivity.objects.first()
        with self.assertRaises(AuditRecordImmutableError):
            row.delete()
        with self.assertRaises(AuditRecordImmutableError):
            VendorActivity.objects.update(action="x")

    def test_contact_email(self):
        url = reverse("admin_console:vendor-contact", kwargs={"slug": "gp"})
        self.assertEqual(self.client.put(url, {"email": "not-an-email"}, format="json").status_code, 400)
        self.client.put(url, {"email": "Ops@GP.com"}, format="json")
        listing = self.client.get(reverse("admin_console:vendor-requests", kwargs={"slug": "gp"})).json()
        self.assertEqual(listing["contact_email"], "ops@gp.com")
        self.assertTrue(VendorActivity.objects.filter(action="contact_changed").exists())


class LinkCheckTests(_ConsoleTestCase):
    def test_find_link_normalises_www_slash_and_relative(self):
        self.assertEqual(svc.find_link(PAGE_WITH_LINK, "https://blog.com/p", "https://acme.com/shoes"), set())
        self.assertEqual(
            svc.find_link(PAGE_NOFOLLOW, "https://blog.com/p", "https://acme.com/shoes/"),
            {"nofollow", "sponsored"},
        )
        self.assertIsNone(
            svc.find_link("<a href='/about'>x</a>", "https://blog.com/p", "https://acme.com/shoes")
        )

    def test_on_domain(self):
        self.assertTrue(svc.on_domain("https://www.blog.com/x", "blog.com"))
        self.assertTrue(svc.on_domain("https://news.blog.com/x", "blog.com"))
        self.assertFalse(svc.on_domain("https://blog.com.evil.io/x", "blog.com"))
        self.assertFalse(svc.on_domain("https://notblog.com/x", "blog.com"))


@override_settings(EMAIL_BACKEND="core.email.resend.ResendEmailBackend", RESEND_API_KEY="")
class EmailConfigTests(_ConsoleTestCase):
    def test_reports_unconfigured(self):
        self.assertFalse(svc.email_configured())


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class CustomerOrderToVendorRequestTests(_ConsoleTestCase):
    """The join between the customer's order and the vendor flow: a paid order with a vendor
    added by hand (no API) is queued, staff can send it in a work request, and approving the
    vendor's link marks the customer's order delivered."""

    def setUp(self):
        super().setUp()
        from apps.analyzer.models import AnalysisRun
        from apps.organizations.models import Organization

        org = Organization.objects.create(name="Acme", owner_email="c@acme.com", url="https://acme.com")
        self.run = AnalysisRun.objects.create(url="https://acme.com", organization=org, email="c@acme.com")
        self.vendor = BacklinkProvider.objects.create(slug="handmade", display_name="Handmade Sites")
        self.product = BacklinkProduct.objects.create(
            provider=self.vendor, sku="blog", domain="blog.com", retail_price_cents=9900
        )
        self.public = APIClient()

    def _place_and_pay(self) -> BacklinkOrder:
        orders = reverse("analyzer:backlink-orders", kwargs={"slug": self.run.slug})
        res = self.public.post(
            orders,
            {
                "product_id": self.product.id,
                "target_url": "https://acme.com/shoes",
                "anchor_text": "great shoes",
                "user_email": "c@acme.com",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()["status"], "pending_payment")
        order = BacklinkOrder.objects.get(id=res.json()["id"])
        pay = reverse(
            "analyzer:backlink-order-confirm-payment", kwargs={"slug": self.run.slug, "order_id": order.id}
        )
        res = self.public.post(pay, {"payment_intent_id": "pi_test"}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        order.refresh_from_db()
        return order

    def test_paid_order_with_manual_vendor_is_queued_not_rejected(self):
        order = self._place_and_pay()
        self.assertEqual(order.status, "queued")
        self.assertEqual(order.provider_order_id, "")
        self.assertIsNotNone(order.ordered_at)
        self.assertIn(order.id, [o.id for o in svc.open_orders(self.vendor)])

    def test_customer_order_flows_through_vendor_request_to_delivered(self):
        order = self._place_and_pay()
        res = self.client.post(
            reverse("admin_console:vendor-requests", kwargs={"slug": "handmade"}),
            {"order_ids": [order.id]},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        created = res.json()
        token = created["link"].split("#", 1)[1]
        item = VendorWorkItem.objects.get(order=order)
        url = reverse("vendor_requests:item", kwargs={"item_id": item.id})
        with mock.patch.object(svc, "start_check"):
            res = self.public.post(
                url,
                {"vendor_status": "published", "live_url": "https://blog.com/post-1"},
                format="json",
                HTTP_X_VENDOR_TOKEN=token,
            )
        self.assertEqual(res.status_code, 200, res.content)
        review = reverse(
            "admin_console:vendor-item-review",
            kwargs={"slug": "handmade", "pk": created["id"], "item_id": item.id},
        )
        self.client.post(review, {"decision": "approve"}, format="json")
        order.refresh_from_db()
        self.assertEqual(order.status, "delivered")
        self.assertEqual(order.proof_url, "https://blog.com/post-1")
        # What the customer's dashboard will read: the order shows delivered with its proof.
        detail = reverse(
            "analyzer:backlink-order-detail", kwargs={"slug": self.run.slug, "order_id": order.id}
        )
        body = self.public.get(detail).json()
        self.assertEqual(body["status"], "delivered")
        self.assertEqual(body["proof_url"], "https://blog.com/post-1")
