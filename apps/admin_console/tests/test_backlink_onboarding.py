"""Staff onboarding of backlink vendors and domains from the console."""

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.admin_console.models import AdminAuditLog
from apps.admin_console.services.tokens import issue_token
from apps.analyzer.models.backlinks import BacklinkProduct, BacklinkProvider

VENDORS = reverse("admin_console:backlink-vendor-create")


def domains_url(slug):
    return reverse("admin_console:backlink-domain-create", kwargs={"slug": slug})


def row(**over):
    base = {"domain": "https://www.TechBlog.com/write-for-us", "link_type": "guest_post", "wholesale": "100.00", "retail": "150.00"}
    return {**base, **over}


class OnboardingTests(TestCase):
    def setUp(self):
        staff = User.objects.create_user(username="ops", email="ops@optiminastic.com", password="x" * 12, is_staff=True)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")

    def test_needs_a_console_token(self):
        self.assertIn(APIClient().post(VENDORS, {}, format="json").status_code, (401, 403))
        self.assertIn(APIClient().post(domains_url("x"), {}, format="json").status_code, (401, 403))

    def test_customer_accounts_are_refused(self):
        user = User.objects.create_user(username="cust", email="c@acme.com", password="x" * 12)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(user)}")
        self.assertIn(c.post(VENDORS, {"display_name": "Evil"}, format="json").status_code, (401, 403))
        self.assertFalse(BacklinkProvider.objects.exists())

    def test_vendor_with_domains_is_created_switched_off(self):
        res = self.client.post(
            VENDORS,
            {
                "display_name": "Link Kings",
                "homepage_url": "https://linkkings.io",
                "domains": [row(niche_tags=["tech", "saas"], country="us", domain_authority=55), row(domain="news.io", link_type="niche_edit", currency="GBP")],
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()["slug"], "link_kings")
        vendor = BacklinkProvider.objects.get(slug="link_kings")
        self.assertFalse(vendor.is_enabled)  # no integration, so customers must not see it
        tb = BacklinkProduct.objects.get(provider=vendor, domain="techblog.com")
        self.assertEqual((tb.wholesale_price_cents, tb.retail_price_cents, tb.country, tb.niche_tags), (10000, 15000, "US", ["tech", "saas"]))
        self.assertEqual(tb.extras["source"], "admin_console")
        self.assertEqual(BacklinkProduct.objects.get(domain="news.io").currency, "GBP")
        log = AdminAuditLog.objects.get(action="backlink_vendor_created")
        self.assertEqual(log.detail["domains"], ["techblog.com", "news.io"])

    def test_vendor_create_is_all_or_nothing(self):
        res = self.client.post(VENDORS, {"display_name": "Half", "domains": [row(), row(domain="bad", link_type="citation")]}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("Domain 2 · Domain", res.json()["detail"])
        self.assertFalse(BacklinkProvider.objects.exists())

    def test_vendor_name_must_be_new_and_slug_avoids_integrations(self):
        BacklinkProvider.objects.create(slug="acme", display_name="Acme")
        self.assertEqual(self.client.post(VENDORS, {"display_name": "acme"}, format="json").status_code, 400)
        res = self.client.post(VENDORS, {"display_name": "FATJOE"}, format="json")  # an integration's slug
        self.assertEqual(res.status_code, 201)
        self.assertNotEqual(res.json()["slug"], "fatjoe")
        self.assertEqual(self.client.post(VENDORS, {"display_name": "New"}, format="json").json()["slug"], "new_2")

    def test_price_and_domain_validation(self):
        BacklinkProvider.objects.create(slug="acme", display_name="Acme")
        cases = [
            (row(retail="90.00"), "Customer price: must be at least our cost"),
            (row(domain="not a domain"), "Domain:"),
            (row(domain_authority=150), "DA:"),
            (row(currency="BTC"), "Currency:"),
            (row(wholesale="-1"), "Our cost:"),
        ]
        for body, message in cases:
            res = self.client.post(domains_url("acme"), body, format="json")
            self.assertEqual(res.status_code, 400, body)
            self.assertIn(message, res.json()["detail"])
        self.assertFalse(BacklinkProduct.objects.exists())

    def test_add_domain_to_a_vendor(self):
        BacklinkProvider.objects.create(slug="acme", display_name="Acme")
        res = self.client.post(domains_url("acme"), row(do_follow=False, lead_time_days=14), format="json")
        self.assertEqual(res.status_code, 201, res.content)
        p = BacklinkProduct.objects.get()
        self.assertEqual((p.domain, p.do_follow, p.lead_time_days, p.sku), ("techblog.com", False, 14, "acme-techblog.com-guest_post"))
        self.assertTrue(AdminAuditLog.objects.filter(action="backlink_domain_added", target="acme:techblog.com").exists())
        dup = self.client.post(domains_url("acme"), row(), format="json")
        self.assertEqual(dup.status_code, 400)
        self.assertIn("already sells", dup.json()["detail"])

    def test_integrated_vendor_needs_the_vendors_listing_id(self):
        BacklinkProvider.objects.create(slug="fatjoe", display_name="FATJOE")
        res = self.client.post(domains_url("fatjoe"), row(), format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("listing ID", res.json()["detail"])
        res = self.client.post(domains_url("fatjoe"), row(sku="FJ-88213"), format="json")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(BacklinkProduct.objects.get().sku, "FJ-88213")

    def test_unknown_vendor_is_404(self):
        self.assertEqual(self.client.post(domains_url("nope"), row(), format="json").status_code, 404)

    def test_overview_says_which_vendors_have_an_integration(self):
        BacklinkProvider.objects.create(slug="fatjoe", display_name="FATJOE")
        BacklinkProvider.objects.create(slug="acme", display_name="Acme", is_enabled=False)
        vendors = {v["slug"]: v for v in self.client.get(reverse("admin_console:backlinks")).json()["vendors"]}
        self.assertTrue(vendors["fatjoe"]["integrated"])
        self.assertFalse(vendors["acme"]["integrated"])
