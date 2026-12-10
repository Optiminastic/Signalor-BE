"""The brand is never its own competitor (the3dprintingstore.in listed itself as a rival)."""

from django.test import SimpleTestCase

from apps.analyzer.services.own_brand import is_own_brand, is_own_site, without_brand
from apps.analyzer.site_audit import mapping

BRAND, SITE = "The 3D Printing Store India", "https://the3dprintingstore.in"


class OwnBrandTests(SimpleTestCase):
    def test_the_brand_by_its_site_name_or_its_site_is_the_brand(self):
        self.assertTrue(is_own_brand("The 3D Printing Store", "", BRAND, SITE))
        self.assertTrue(is_own_brand("3DP", "https://www.the3dprintingstore.in/", BRAND, SITE))
        self.assertTrue(is_own_site("shop.the3dprintingstore.in", SITE))

    def test_a_real_rival_is_not_the_brand(self):
        self.assertFalse(is_own_brand("PrintMe3D", "https://printme3d.in", BRAND, SITE))
        self.assertFalse(is_own_site("notthe3dprintingstore.in", SITE))  # suffix, not a subdomain
        self.assertFalse(is_own_brand("Anyone", "", "", ""))

    def test_the_leaderboard_lists_the_brand_once(self):
        board = [
            {"name": BRAND, "domain": "the3dprintingstore.in", "is_you": True},
            {"name": "The 3D Printing Store", "domain": "the3dprintingstore.in", "is_you": False},
            {"name": "PrintMe3D", "domain": "printme3d.in", "is_you": False},
        ]
        self.assertEqual([p["name"] for p in without_brand(board)], [BRAND, "PrintMe3D"])
        competitors = mapping.competitors({"overview": {"leaderboard": board}})
        self.assertEqual([c["name"] for c in competitors], ["PrintMe3D"])
