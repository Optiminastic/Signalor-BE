from django.test import TestCase

from apps.analyzer.models import CompetitorChoice
from apps.analyzer.site_audit import brand_setup
from apps.organizations.models import BrandProfile, Organization


class BrandSetupTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="LTM", owner_email="o@x.example", url="https://ltm.com")

    def _profile(self, status=BrandProfile.Status.APPROVED):
        BrandProfile.objects.create(
            organization=self.org,
            status=status,
            audience={"target_markets": ["United States"]},
            competitors=[{"name": "Accenture", "url": "accenture.com"}, {"name": "Infosys", "url": ""}],
        )

    def test_market_and_competitors_from_the_approved_profile(self):
        self._profile()
        self.assertEqual(brand_setup.market(self.org), "United States")
        self.assertEqual(
            brand_setup.competitors(self.org),
            [{"name": "Accenture", "domain": "accenture.com"}, {"name": "Infosys", "domain": ""}],
        )

    def test_later_adds_and_removes_on_the_competitors_page_apply(self):
        self._profile()
        CompetitorChoice.objects.create(
            organization=self.org, key="infosys", name="Infosys", choice="removed"
        )
        CompetitorChoice.objects.create(
            organization=self.org, key="wipro", name="Wipro", url="https://wipro.com", choice="added"
        )
        names = [c["name"] for c in brand_setup.competitors(self.org)]
        self.assertEqual(names, ["Accenture", "Wipro"])

    def test_an_unapproved_profile_sets_nothing(self):
        self._profile(BrandProfile.Status.PENDING)
        self.assertEqual(brand_setup.market(self.org), "")
        self.assertEqual(brand_setup.competitors(self.org), [])
