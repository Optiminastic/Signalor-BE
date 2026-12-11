"""User page insights: health, setup, problems, billing, source, and the audited phone reveal."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import InvoiceRecord, User
from apps.admin_console.models import AdminAuditLog
from apps.analyzer.models import AnalysisRun
from apps.integrations.models import Integration

from .test_console import CUSTOMER, _ConsoleTestCase


class UserInsightsTests(_ConsoleTestCase):
    def _insights(self):
        res = self.client.get(reverse("admin_console:user", kwargs={"email": CUSTOMER}))
        self.assertEqual(res.status_code, 200)
        return res.json()

    def test_insights_cover_setup_usage_and_results(self):
        Integration.objects.create(organization=self.org, provider="google_search_console", is_active=True)
        body = self._insights()
        ins = body["insights"]
        brand = ins["brands"][0]
        steps = {s["id"]: s["done"] for s in brand["setup"]["steps"]}
        self.assertTrue(steps["analysis"])
        self.assertTrue(steps["search_console"])
        self.assertFalse(steps["google_analytics"])
        self.assertNotIn("invite", steps)  # individual account
        self.assertEqual(ins["setup_summary"]["done"], brand["setup"]["done"])
        self.assertEqual(brand["usage"]["runs_30d"], 1)
        self.assertIn(ins["health"]["status"], ("healthy", "new", "at_risk"))

    def test_problems_list_failed_runs_payments_and_disconnected_integrations(self):
        AnalysisRun.objects.create(
            organization=self.org,
            url="https://acme.com",
            email=CUSTOMER,
            status="failed",
            error_message="Crawl timed out",
        )
        Integration.objects.create(organization=self.org, provider="wordpress", is_active=False)
        InvoiceRecord.objects.create(email=CUSTOMER, payment_id="p_fail", amount=49, status="failed")
        ins = self._insights()["insights"]
        kinds = {p["kind"] for p in ins["problems"]}
        self.assertEqual(kinds, {"analysis", "integration", "payment"})
        self.assertTrue(any(p["detail"] == "Crawl timed out" for p in ins["problems"]))
        self.assertEqual(ins["billing"]["failed_payments_30d"], 1)
        self.assertEqual(ins["health"]["status"], "at_risk")
        self.assertIn("Failed payment in the last 30 days", ins["health"]["reasons"])

    def test_inactive_account_is_at_risk(self):
        AnalysisRun.objects.filter(email=CUSTOMER).update(created_at=timezone.now() - timedelta(days=40))
        ins = self._insights()["insights"]
        self.assertEqual(ins["health"]["status"], "at_risk")
        self.assertTrue(any(r.startswith("No activity") for r in ins["health"]["reasons"]))

    def test_phone_is_masked_and_reveal_is_audited(self):
        User.objects.create_user(
            username="owner", email=CUSTOMER, password="x-y-z-1-2-3", phone_number="+44 7700 900123"
        )
        profile = self._insights()["profile"]
        self.assertNotIn("phone_number", profile)
        self.assertTrue(profile["phone_masked"].endswith("23"))
        self.assertNotIn("7700", profile["phone_masked"])

        res = self.client.post(reverse("admin_console:user-phone", kwargs={"email": CUSTOMER}))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["phone_number"], "+44 7700 900123")
        self.assertTrue(AdminAuditLog.objects.filter(action="phone_revealed", target=CUSTOMER).exists())

    def test_phone_reveal_needs_staff_and_a_real_account(self):
        url = reverse("admin_console:user-phone", kwargs={"email": CUSTOMER})
        self.assertEqual(APIClient().post(url).status_code, 401)
        ghost = reverse("admin_console:user-phone", kwargs={"email": "ghost@nowhere.com"})
        self.assertEqual(self.client.post(ghost).status_code, 404)
