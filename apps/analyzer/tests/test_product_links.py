"""Product and service links on the brand profile. No network: pages and sessions are faked.

Run: python manage.py test apps.analyzer.tests.test_product_links
"""

from unittest import mock

import requests
from bs4 import BeautifulSoup
from django.test import SimpleTestCase

from apps.analyzer.services import product_links as pl
from apps.analyzer.services.onboarding_profile import DraftProfile
from apps.analyzer.url_guard import SSRFValidationError

BASE = "https://acme.example"
SVC = "apps.analyzer.services.product_links"


def collect(html):
    return pl.collect(BeautifulSoup(html, "html.parser"), BASE)


class CollectTests(SimpleTestCase):
    def test_product_pages_first_and_other_pages_left_out(self):
        rows = collect(
            """<a href="/">Home</a><a href="/about-us">About</a><a href="/blog/a-post">Post</a>
            <a href="/coin">Coin</a><a href="/collections/bags?ref=menu">Bags</a>
            <a href="https://www.acme.example/collections/bags/">Bags again</a>
            <a href="/services/customer-support">Support desks</a><a href="/files/list.pdf">List</a>
            <a href="https://other.example/products/x">Other</a><a href="mailto:a@acme.example">Mail</a>
            <a href="https://careers.acme.example/jobs">Jobs</a><a href="https://kite.acme.example">Kite</a>"""
        )
        self.assertEqual([r["name"] for r in rows], ["Bags", "Support desks", "Coin", "Kite"])
        self.assertEqual(rows[0]["url"], f"{BASE}/collections/bags")

    def test_a_vague_link_is_named_after_its_address(self):
        self.assertEqual(collect('<a href="/collections/face-wash">Shop now</a>')[0]["name"], "face wash")

    def test_no_page_or_a_broken_address_gives_nothing(self):
        self.assertEqual(pl.collect(None, BASE), [])
        self.assertEqual(collect('<a href="http://[bad">x</a>'), [])


class ResolveTests(SimpleTestCase):
    links = [{"name": "Bags", "url": f"{BASE}/bags"}, {"name": "Kits", "url": f"{BASE}/kits"}]

    def resolve(self, products, opens=True):
        with mock.patch(
            f"{SVC}._opens", side_effect=lambda url: opens if isinstance(opens, bool) else opens[url]
        ):
            return pl.resolve([pl.DraftProduct(**p) for p in products], self.links)

    def test_only_listed_links_are_used_each_once(self):
        found = self.resolve(
            [
                {"name": "Bags", "link": 1},
                {"name": "More bags", "link": 1},
                {"name": "Unknown", "link": 9},
                {"name": "Negative", "link": -1},
                {"name": " "},
            ]
        )
        self.assertEqual(found["products"], ["Bags", "More bags", "Unknown", "Negative"])
        self.assertEqual(found["product_links"], {"Bags": f"{BASE}/bags"})

    def test_a_missing_page_keeps_the_name_without_a_link(self):
        found = self.resolve(
            [{"name": "Bags", "link": 1}, {"name": "Kits", "link": 2}],
            opens={f"{BASE}/bags": False, f"{BASE}/kits": True},
        )
        self.assertEqual(found, {"products": ["Bags", "Kits"], "product_links": {"Kits": f"{BASE}/kits"}})

    def test_no_more_than_the_limit(self):
        found = self.resolve([{"name": f"P{i}"} for i in range(20)])
        self.assertEqual(len(found["products"]), pl.MAX_PRODUCTS)

    def test_plain_names_from_the_model_are_accepted(self):
        self.assertEqual(DraftProfile(products=["Bags"]).products[0].name, "Bags")


class OpensTests(SimpleTestCase):
    def opens(self, status=200, landed=f"{BASE}/bags", error=None):
        session = mock.MagicMock()
        get = session.__enter__.return_value.get
        get.return_value.__enter__.return_value = mock.Mock(status_code=status, url=landed)
        get.side_effect = error
        with mock.patch(f"{SVC}.guarded_session", return_value=session):
            return pl._opens(f"{BASE}/bags")

    def test_a_page_that_is_gone_or_sends_you_home_is_missing(self):
        self.assertTrue(self.opens())
        self.assertFalse(self.opens(status=404))
        self.assertFalse(self.opens(landed=f"{BASE}/"))

    def test_a_site_that_refuses_or_is_slow_keeps_its_link(self):
        self.assertTrue(self.opens(status=403))
        self.assertTrue(self.opens(error=requests.Timeout()))

    def test_no_connection_or_a_private_address_is_dropped(self):
        self.assertFalse(self.opens(error=requests.ConnectionError()))
        self.assertFalse(self.opens(error=SSRFValidationError("private")))
