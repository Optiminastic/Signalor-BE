"""Regression: GA4 data is the selected brand's, never the account's first brand's.

Pre-launch audit #04: the Overview said "Connect Google Analytics" for a brand while its
Trends tab showed another brand's GA4 sessions, because the data endpoint ignored org_id.
"""

from django.test import TestCase
from django.urls import reverse

from apps.integrations.models import Integration
from apps.organizations.models import Organization

OWNER = "owner@agency.in"


class GaDataBrandScopeTests(TestCase):
    def setUp(self):
        self.first = Organization.objects.create(name="First", url="https://first.in", owner_email=OWNER)
        self.second = Organization.objects.create(name="Second", url="https://second.in", owner_email=OWNER)
        Integration.objects.create(
            organization=self.first,
            provider=Integration.Provider.GOOGLE_ANALYTICS,
            is_active=True,
            metadata={"property_id": "1"},
        )
        self.url = reverse("integrations:ga-data")

    def test_a_brand_without_ga4_does_not_get_another_brands_data(self):
        resp = self.client.get(self.url, {"email": OWNER, "org_id": self.second.id})
        self.assertEqual(resp.status_code, 404)

    def test_someone_elses_brand_is_refused(self):
        other = Organization.objects.create(name="Other", url="https://o.in", owner_email="x@o.in")
        resp = self.client.get(self.url, {"email": OWNER, "org_id": other.id})
        self.assertEqual(resp.status_code, 403)
