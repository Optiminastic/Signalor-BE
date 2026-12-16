"""Staff onboarding of backlink vendors and domains from the console."""

from django.test import TestCase, override_settings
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
    base = {
        "domain": "https://www.TechBlog.com/write-for-us",
        "link_rel": "follow",
        "domain_type": "niche_blog",
        "domain_authority": 55,
        "domain_rank": 60,
        "niche_tags": ["tech"],
        "spam_score": 1,
        "monthly_traffic": 5000,
        "wholesale": "100.00",
    }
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
                "domains": [
                    row(niche_tags=["tech", "saas"], country="us", spam_score=3, monthly_traffic=12000),
                    row(domain="news.io", link_rel="sponsored", domain_type="news_media", currency="INR"),
                ],
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()["slug"], "link_kings")
        vendor = BacklinkProvider.objects.get(slug="link_kings")
        self.assertFalse(vendor.is_enabled)  # no integration, so customers must not see it
        tb = BacklinkProduct.objects.get(provider=vendor, domain="techblog.com")
        self.assertEqual((tb.wholesale_price_cents, tb.retail_price_cents, tb.country, tb.niche_tags), (10000, 13000, "US", ["tech", "saas"]))  # cost + 30%
        self.assertEqual(tb.extras["source"], "admin_console")
        self.assertEqual((tb.extras["link_rel"], tb.extras["domain_type"], tb.extras["spam_score"]), ("follow", "niche_blog", 3))
        self.assertEqual((tb.domain_authority, tb.domain_rank, tb.monthly_traffic, tb.do_follow), (55, 60, 12000, True))
        news = BacklinkProduct.objects.get(domain="news.io")
        self.assertEqual((news.currency, news.do_follow, news.extras["link_rel"]), ("INR", False, "sponsored"))
        log = AdminAuditLog.objects.get(action="backlink_vendor_created")
        self.assertEqual(log.detail["domains"], ["techblog.com", "news.io"])

    def test_vendor_create_is_all_or_nothing(self):
        res = self.client.post(VENDORS, {"display_name": "Half", "domains": [row(), row(domain="bad")]}, format="json")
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
            (row(domain="not a domain"), "Domain:"),
            (row(domain_authority=150), "DA:"),
            (row(currency="BTC"), "Currency:"),
            (row(currency="GBP"), "Currency:"),
            (row(wholesale="-1"), "Our cost:"),
            (row(domain_authority=None), "DA:"),
            (row(domain_rank=None), "DR:"),
            (row(domain_rank=101), "DR:"),
            (row(link_rel="dofollow-ish"), "Link type:"),
            (row(domain_type="casino"), "Domain type:"),
            (row(spam_score=101), "Spam score:"),
            (row(niche_tags=[]), "Niches: Add at least one niche"),
            (row(niche_tags=["  "]), "Niches:"),
            (row(spam_score=""), "Spam score: Enter a number"),  # the form's empty box
            (row(spam_score="abc"), "Spam score: Enter a number"),
            (row(monthly_traffic=None), "Organic traffic: Enter monthly"),
            ({k: v for k, v in row().items() if k != "spam_score"}, "Spam score:"),
            ({k: v for k, v in row().items() if k != "niche_tags"}, "Niches: Add at least one niche"),
        ]
        for body, message in cases:
            res = self.client.post(domains_url("acme"), body, format="json")
            self.assertEqual(res.status_code, 400, body)
            self.assertIn(message, res.json()["detail"])
        self.assertFalse(BacklinkProduct.objects.exists())

    def test_add_domain_to_a_vendor(self):
        BacklinkProvider.objects.create(slug="acme", display_name="Acme")
        res = self.client.post(domains_url("acme"), row(link_rel="ugc", lead_time_days=14), format="json")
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


class UnpricedDomainTests(TestCase):
    """Customer price is optional. A domain without one is kept, but customers never see or buy it."""

    def setUp(self):
        staff = User.objects.create_user(username="ops", email="ops@optiminastic.com", password="x" * 12, is_staff=True)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")

    def test_customer_price_is_cost_plus_commission_whatever_is_sent(self):
        BacklinkProvider.objects.create(slug="acme", display_name="Acme")
        res = self.client.post(domains_url("acme"), row(wholesale="87.00", retail="1.00"), format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(BacklinkProduct.objects.get().retail_price_cents, 11310)  # 87 x 1.30, the sent 1.00 ignored
        listed = self.client.get(reverse("admin_console:backlink-domains"), {"vendor": "acme"}).json()["results"][0]
        self.assertEqual(listed["margin_pct"], 23.1)  # 30% on cost = 23.1% of the customer price
        self.assertEqual((listed["link_rel_label"], listed["domain_type_label"]), ("Follow", "Niche Blogs"))


class DomainFilterTests(TestCase):
    def setUp(self):
        staff = User.objects.create_user(username="ops", email="ops@optiminastic.com", password="x" * 12, is_staff=True)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")
        v = BacklinkProvider.objects.create(slug="acme", display_name="Acme")
        BacklinkProduct.objects.create(provider=v, sku="1", domain="news.com", extras={"link_rel": "sponsored", "domain_type": "news_media"}, do_follow=False)
        BacklinkProduct.objects.create(provider=v, sku="2", domain="blog.com", extras={"link_rel": "follow", "domain_type": "niche_blog"})
        BacklinkProduct.objects.create(provider=v, sku="3", domain="legacy.com", do_follow=True)  # from before link types

    def domains(self, **params):
        res = self.client.get(reverse("admin_console:backlink-domains"), {"vendor": "acme", **params})
        self.assertEqual(res.status_code, 200, res.content)
        return sorted(r["domain"] for r in res.json()["results"])

    def test_filter_by_link_type_and_domain_type(self):
        self.assertEqual(self.domains(rel="sponsored"), ["news.com"])
        self.assertEqual(self.domains(rel="follow"), ["blog.com", "legacy.com"])
        self.assertEqual(self.domains(domain_type="niche_blog"), ["blog.com"])
        self.assertEqual(self.domains(rel="nonsense"), ["blog.com", "legacy.com", "news.com"])


def detail_url(slug, pk):
    return reverse("admin_console:backlink-domain-detail", kwargs={"slug": slug, "pk": pk})


class EditDomainTests(TestCase):
    def setUp(self):
        staff = User.objects.create_user(username="ops", email="ops@optiminastic.com", password="x" * 12, is_staff=True)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")
        BacklinkProvider.objects.create(slug="acme", display_name="Acme")
        BacklinkProvider.objects.create(slug="other", display_name="Other")
        res = self.client.post(domains_url("acme"), row(), format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.pk = res.json()["id"]

    def test_edit_replaces_fields_and_is_audited(self):
        res = self.client.put(
            detail_url("acme", self.pk),
            row(link_rel="sponsored", domain_type="news_media", spam_score=9, domain_rank=70, niche_tags=["finance"], wholesale="200.00"),
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        p = BacklinkProduct.objects.get(pk=self.pk)
        self.assertEqual((p.domain_rank, p.retail_price_cents, p.niche_tags, p.do_follow), (70, 26000, ["finance"], False))  # new cost + 30%
        self.assertEqual((p.extras["link_rel"], p.extras["domain_type"], p.extras["spam_score"]), ("sponsored", "news_media", 9))
        self.assertEqual(p.extras["source"], "admin_console")  # kept
        log = AdminAuditLog.objects.get(action="backlink_domain_edited")
        self.assertEqual(log.detail["changed"]["domain_rank"], {"from": 60, "to": 70})

    @override_settings(BACKLINK_COMMISSION_PCT=50)
    def test_commission_rate_is_a_setting(self):
        self.assertEqual(self.client.put(detail_url("acme", self.pk), row(), format="json").status_code, 200)
        self.assertEqual(BacklinkProduct.objects.get(pk=self.pk).retail_price_cents, 15000)  # 100 x 1.50

    def test_same_validation_as_adding(self):
        res = self.client.put(detail_url("acme", self.pk), row(domain_rank=None), format="json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(BacklinkProduct.objects.get(pk=self.pk).domain_rank, 60)

    def test_cannot_edit_through_another_vendor_or_without_staff(self):
        self.assertEqual(self.client.put(detail_url("other", self.pk), row(), format="json").status_code, 404)
        self.assertIn(APIClient().put(detail_url("acme", self.pk), row(), format="json").status_code, (401, 403))

    def test_cannot_rename_onto_a_domain_the_vendor_already_sells(self):
        self.client.post(domains_url("acme"), row(domain="second.com"), format="json")
        res = self.client.put(detail_url("acme", self.pk), row(domain="second.com"), format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("already sells", res.json()["detail"] if "detail" in res.json() else str(res.json()))
