"""Customers' backlink requests in the console: access, list, filters, status changes."""

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.admin_console.models import AdminAuditLog
from apps.admin_console.services.tokens import issue_token
from apps.analyzer.models import BacklinkProduct, BacklinkProvider, BacklinkRequest
from apps.organizations.models import Organization

LIST = reverse("admin_console:backlink-requests")


class BacklinkRequestConsoleTests(TestCase):
    def setUp(self):
        self.client = self._client("staff", is_staff=True)
        org = Organization.objects.create(name="Acme", owner_email="ana@acme.com", url="https://acme.com")
        self.item = BacklinkRequest.objects.create(
            organization=org, domain="reviews.net", requested_by="ana@acme.com", prompts=3
        )
        BacklinkRequest.objects.create(organization=org, domain="news.net", status="declined")

    def _client(self, name, **flags):
        user = User.objects.create_user(username=name, email=f"{name}@x.com", password="x" * 12, **flags)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(user)}")
        return client

    def status_url(self):
        return reverse("admin_console:backlink-request-status", args=[self.item.pk])

    def test_only_staff(self):
        for client in (APIClient(), self._client("someone")):
            self.assertIn(client.get(LIST).status_code, (401, 403))
            res = client.post(self.status_url(), {"status": "working"}, format="json")
            self.assertIn(res.status_code, (401, 403))

    def test_lists_and_filters(self):
        data = self.client.get(LIST).json()
        self.assertEqual((data["count"], data["new"]), (2, 1))
        only = self.client.get(LIST, {"status": "new", "q": "acme"}).json()["results"]
        self.assertEqual([r["domain"] for r in only], ["reviews.net"])
        self.assertEqual((only[0]["brand"], only[0]["prompts"], only[0]["listed"]), ("Acme", 3, False))
        me = self.client.get(reverse("admin_console:me")).json()
        self.assertEqual(me["new_backlink_requests"], 1)

    def test_says_when_the_site_is_for_sale(self):
        vendor = BacklinkProvider.objects.create(slug="v", display_name="V")
        BacklinkProduct.objects.create(
            provider=vendor, sku="1", domain="reviews.net", retail_price_cents=100_000
        )
        rows = self.client.get(LIST, {"q": "reviews"}).json()["results"]
        self.assertTrue(rows[0]["listed"])

    def test_a_status_change_is_saved_and_logged(self):
        res = self.client.post(self.status_url(), {"status": "working"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "working")
        log = AdminAuditLog.objects.get(action="backlink_request_status_changed")
        self.assertEqual(log.detail["to"], "working")
        self.assertEqual(self.client.post(self.status_url(), {"status": "x"}, format="json").status_code, 400)
