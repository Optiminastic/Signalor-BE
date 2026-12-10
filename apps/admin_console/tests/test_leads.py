"""Lead-gen form submissions in the console: list, filters, status changes, export."""

from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import EnterpriseLead, GrowthLead, User
from apps.admin_console.models import AdminAuditLog
from apps.admin_console.selectors import leads as leads_selector
from apps.admin_console.services.tokens import issue_token


def growth(**kw):
    data = {
        "full_name": "Ana",
        "email": "ana@acme.com",
        "company_name": "Acme",
        "website": "https://acme.com",
        "service": "geo",
        "services": ["geo"],
        "goals": "More AI answers",
    }
    return GrowthLead.objects.create(**{**data, **kw})


class _Base(TestCase):
    def setUp(self):
        staff = User.objects.create_user(
            username="staff", email="staff@optiminastic.com", password="x" * 12, is_staff=True
        )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")

    def leads(self, **params):
        return self.client.get(reverse("admin_console:leads"), params)


class AccessTests(TestCase):
    def test_signed_out_and_non_staff_callers_are_refused(self):
        growth()
        anon = APIClient().get(reverse("admin_console:leads"))
        self.assertIn(anon.status_code, (401, 403))
        user = User.objects.create_user(username="u", email="u@x.com", password="x" * 12)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(user)}")
        self.assertIn(client.get(reverse("admin_console:leads")).status_code, (401, 403))
        url = reverse("admin_console:lead-status", args=["growth", 1])
        self.assertIn(client.post(url, {"status": "won"}, format="json").status_code, (401, 403))


class ListTests(_Base):
    def test_growth_leads_newest_first_with_choices_and_new_counts(self):
        old = growth(email="old@x.com")
        GrowthLead.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=40))
        growth(email="new@x.com", status="contacted")
        EnterpriseLead.objects.create(brand_name="Big", email="b@big.com")
        data = self.leads().json()
        self.assertEqual([r["email"] for r in data["results"]], ["new@x.com", "old@x.com"])
        self.assertEqual(data["new"], {"growth": 1, "enterprise": 1})
        self.assertIn({"value": "qualified", "label": "Qualified"}, data["statuses"])
        self.assertNotIn("all", [s["value"] for s in data["services"]])

    def test_filters_status_service_window_and_search(self):
        growth(email="a@x.com", service="seo", services=["seo"])
        growth(email="b@x.com", service="all", services=["seo", "geo", "aeo"], status="won")
        old = growth(email="c@x.com", company_name="Zeta Labs")
        GrowthLead.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=40))
        emails = lambda **p: sorted(r["email"] for r in self.leads(**p).json()["results"])  # noqa: E731
        self.assertEqual(emails(service="seo"), ["a@x.com", "b@x.com"])
        self.assertEqual(emails(status="won"), ["b@x.com"])
        self.assertEqual(emails(days=30), ["a@x.com", "b@x.com"])
        self.assertEqual(emails(q="zeta"), ["c@x.com"])

    def test_me_counts_new_leads_for_the_sidebar(self):
        growth()
        growth(status="won")
        EnterpriseLead.objects.create(brand_name="Big")
        self.assertEqual(self.client.get(reverse("admin_console:me")).json()["new_leads"], 2)

    def test_enterprise_leads_and_unknown_kind(self):
        EnterpriseLead.objects.create(brand_name="Big", email="b@big.com", ai_engines=["chatgpt"])
        row = self.leads(kind="enterprise").json()["results"][0]
        self.assertEqual((row["brand_name"], row["ai_engines"]), ("Big", ["chatgpt"]))
        self.assertEqual(self.leads(kind="secret").status_code, 404)

    def test_rows_match_the_export_columns(self):
        for kind, row in leads_selector.ROW.items():
            lead = growth() if kind == "growth" else EnterpriseLead.objects.create(brand_name="B")
            self.assertEqual(tuple(row(lead)), leads_selector.COLUMNS[kind])


class StatusTests(_Base):
    def post(self, kind, lead_id, status):
        url = reverse("admin_console:lead-status", args=[kind, lead_id])
        return self.client.post(url, {"status": status}, format="json")

    def test_changing_status_saves_and_is_audited_once(self):
        lead = growth()
        res = self.post("growth", lead.id, "contacted")
        self.assertEqual((res.status_code, res.json()["status"]), (200, "contacted"))
        self.post("growth", lead.id, "contacted")  # unchanged: no second audit row
        lead.refresh_from_db()
        self.assertEqual(lead.status, "contacted")
        rows = AdminAuditLog.objects.filter(action="lead_status_changed")
        self.assertEqual(rows.count(), 1)
        self.assertEqual(
            (rows[0].target, rows[0].detail), (f"growth-lead:{lead.id}", {"from": "new", "to": "contacted"})
        )

    def test_invalid_status_unknown_lead_and_kind(self):
        lead = EnterpriseLead.objects.create(brand_name="B")
        self.assertEqual(self.post("enterprise", lead.id, "qualified").status_code, 400)  # growth-only status
        self.assertEqual(self.post("enterprise", 9999, "won").status_code, 404)
        self.assertEqual(self.post("nope", lead.id, "won").status_code, 404)


class ExportTests(_Base):
    def test_csv_has_the_columns_respects_filters_and_is_audited(self):
        growth(email="a@x.com", status="won", company_name="=cmd")
        growth(email="b@x.com")
        res = self.client.get(reverse("admin_console:export", args=["growth-leads"]), {"status": "won"})
        lines = res.content.decode().strip().splitlines()
        self.assertEqual(lines[0], ",".join(leads_selector.COLUMNS["growth"]))
        self.assertEqual(len(lines), 2)
        self.assertIn("'=cmd", lines[1])  # spreadsheet formula neutralised
        self.assertTrue(AdminAuditLog.objects.filter(action="exported", target="growth-leads").exists())
