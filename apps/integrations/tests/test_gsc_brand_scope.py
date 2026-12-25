"""Regression: Search Console calls act on the selected brand, never the account's first.

Connecting stored the Google sign-in on the brand on screen, but listing properties,
choosing one, syncing and reading data all ignored ``org_id`` and used the account's
first brand. On any other brand the picker found nothing, or bound the property to
the wrong brand. Google Analytics had the same gap in the frontend only.
"""

from unittest import mock

from django.test import TestCase
from django.urls import reverse

from apps.integrations.models import Integration
from apps.organizations.models import Organization

OWNER = "owner@agency.in"
GSC = Integration.Provider.GOOGLE_SEARCH_CONSOLE
GA = Integration.Provider.GOOGLE_ANALYTICS


class BrandScopeTestCase(TestCase):
    def setUp(self):
        self.first = Organization.objects.create(name="First", url="https://first.in", owner_email=OWNER)
        self.second = Organization.objects.create(name="Second", url="https://second.in", owner_email=OWNER)

    def connect(self, org, provider, metadata=None):
        return Integration.objects.create(
            organization=org, provider=provider, is_active=True, metadata=metadata or {}
        )


class GscBrandScopeTests(BrandScopeTestCase):
    def test_choosing_a_property_binds_it_to_the_brand_on_screen(self):
        first, second = self.connect(self.first, GSC), self.connect(self.second, GSC)
        resp = self.client.post(
            reverse("integrations:gsc-select-site"),
            {"email": OWNER, "site_url": "sc-domain:second.in", "org_id": self.second.id},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(second.metadata.get("site_url"), "sc-domain:second.in")
        self.assertNotIn("site_url", first.metadata)

    def test_properties_are_listed_with_the_selected_brands_sign_in(self):
        second = self.connect(self.second, GSC)
        with mock.patch("apps.integrations.services.gsc.list_gsc_sites", return_value=[]) as sites:
            resp = self.client.get(
                reverse("integrations:gsc-sites"), {"email": OWNER, "org_id": self.second.id}
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(sites.call_args.args[0].pk, second.pk)

    def test_a_brand_without_search_console_does_not_borrow_another_brands(self):
        self.connect(self.first, GSC, {"site_url": "sc-domain:first.in"})
        for name in ("gsc-sites", "gsc-data"):
            resp = self.client.get(
                reverse(f"integrations:{name}"), {"email": OWNER, "org_id": self.second.id}
            )
            self.assertEqual(resp.status_code, 404, name)

    def test_sync_needs_the_selected_brands_own_property(self):
        self.connect(self.first, GSC, {"site_url": "sc-domain:first.in"})
        self.connect(self.second, GSC)
        url = f"{reverse('integrations:gsc-sync')}?email={OWNER}&org_id={self.second.id}"
        self.assertEqual(self.client.post(url).status_code, 400)

    def test_someone_elses_brand_is_refused(self):
        other = Organization.objects.create(name="Other", url="https://o.in", owner_email="x@o.in")
        self.connect(other, GSC, {"site_url": "sc-domain:o.in"})
        resp = self.client.get(reverse("integrations:gsc-data"), {"email": OWNER, "org_id": other.id})
        self.assertEqual(resp.status_code, 403)

    def test_without_a_brand_the_first_one_is_still_used(self):
        self.connect(self.first, GSC)
        with mock.patch("apps.integrations.services.gsc.list_gsc_sites", return_value=[]):
            resp = self.client.get(reverse("integrations:gsc-sites"), {"email": OWNER})
        self.assertEqual(resp.status_code, 200)


class GaPropertyBrandScopeTests(BrandScopeTestCase):
    def test_choosing_a_property_binds_it_to_the_brand_on_screen(self):
        first, second = self.connect(self.first, GA), self.connect(self.second, GA)
        resp = self.client.post(
            reverse("integrations:ga-select-property"),
            {"email": OWNER, "property_id": "222", "property_name": "Second", "org_id": self.second.id},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(second.metadata.get("property_id"), "222")
        self.assertNotIn("property_id", first.metadata)
