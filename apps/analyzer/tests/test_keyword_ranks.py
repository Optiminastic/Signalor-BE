"""Keyword tracking: Google position per saved keyword, its change, and the endpoint."""

from unittest import mock

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun
from apps.analyzer.services import keyword_ranks
from apps.organizations.models import BrandKeyword, KeywordRank, Organization

OWNER = "owner@acme.example"


def serp(*domains):
    """The rows fetch_serper returns for a results page, best first."""
    return [
        {"position": place, "url": f"https://{domain}/page", "domain": domain, "title": f"{domain} page"}
        for place, domain in enumerate(domains, 1)
    ]


class PositionTests(TestCase):
    def test_first_result_on_the_brand_domain_wins(self):
        rows = serp("a.com", "acme.example", "acme.example")
        self.assertEqual(keyword_ranks.position_in(rows, "acme.example")["position"], 2)

    def test_subdomains_count_as_the_brand(self):
        rows = serp("a.com", "blog.acme.example")
        self.assertEqual(keyword_ranks.position_in(rows, "acme.example")["position"], 2)

    def test_a_lookalike_domain_does_not_count(self):
        rows = serp("notacme.example", "acme.example.evil.com")
        self.assertIsNone(keyword_ranks.position_in(rows, "acme.example"))

    def test_brand_domain_ignores_scheme_and_www(self):
        self.assertEqual(keyword_ranks.brand_domain("https://www.Acme.example/about"), "acme.example")
        self.assertEqual(keyword_ranks.brand_domain(""), "")


class KeywordCase(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.example", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://acme.example",
            email=OWNER,
            brand_name="Acme",
            organization=self.org,
            status="complete",
        )
        self.shoes = BrandKeyword.objects.create(organization=self.org, keyword="running shoes")
        self.socks = BrandKeyword.objects.create(organization=self.org, keyword="wool socks")


class RefreshTests(KeywordCase):
    def refresh(self, **by_query):
        def fetch(query, num=10, **_):
            return by_query.get(query, [])

        keyword_ranks.refresh_keywords(self.org, fetch=fetch)

    def test_records_one_check_per_keyword(self):
        self.refresh(**{"running shoes": serp("a.com", "acme.example")})
        shoes = KeywordRank.objects.get(keyword=self.shoes)
        self.assertEqual((shoes.position, shoes.url), (2, "https://acme.example/page"))
        self.assertIsNone(KeywordRank.objects.get(keyword=self.socks).position)

    def test_a_failed_lookup_records_nothing_for_that_keyword(self):
        def boom(query, num=10, **_):
            raise RuntimeError("serper down")

        keyword_ranks.refresh_keywords(self.org, fetch=boom)
        self.assertEqual(KeywordRank.objects.count(), 0)

    def test_rows_show_latest_position_and_the_change(self):
        self.refresh(**{"running shoes": serp("a.com", "b.com", "acme.example")})
        self.refresh(**{"running shoes": serp("acme.example")})
        row = next(r for r in keyword_ranks.keyword_rows(self.org) if r["keyword"] == "running shoes")
        self.assertEqual((row["position"], row["previous_position"], row["change"]), (1, 3, 2))

    def test_change_is_none_when_either_check_missed_the_top_results(self):
        self.refresh(**{"running shoes": serp("acme.example")})
        self.refresh(**{"running shoes": serp("a.com")})
        row = next(r for r in keyword_ranks.keyword_rows(self.org) if r["keyword"] == "running shoes")
        self.assertIsNone(row["position"])
        self.assertIsNone(row["change"])

    def test_a_fresh_check_is_not_repeated_within_the_hour(self):
        self.assertTrue(keyword_ranks.needs_refresh(self.org))
        self.refresh(**{"running shoes": serp("acme.example")})
        self.assertFalse(keyword_ranks.needs_refresh(self.org))

    def test_summary_counts_top_ten_and_movers(self):
        self.refresh(**{"running shoes": serp("a.com", "acme.example")})
        self.refresh(**{"running shoes": serp("acme.example")})
        summary = keyword_ranks.summarize(keyword_ranks.keyword_rows(self.org))
        self.assertEqual(summary, {"tracked": 2, "top10": 1, "improved": 1, "declined": 0})


class EndpointTests(KeywordCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.url = reverse("analyzer:keyword-ranks", kwargs={"slug": self.run.slug})

    def test_get_lists_the_saved_keywords(self):
        body = self.client.get(self.url).json()
        self.assertEqual([r["keyword"] for r in body["keywords"]], ["running shoes", "wool socks"])
        self.assertEqual(body["summary"]["tracked"], 2)

    def test_post_adds_a_keyword_once(self):
        for _ in range(2):
            res = self.client.post(self.url, {"keyword": "  Trail Shoes "}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(BrandKeyword.objects.filter(organization=self.org, keyword="trail shoes").count(), 1)

    def test_post_rejects_a_blank_keyword(self):
        self.assertEqual(self.client.post(self.url, {"keyword": "  "}, format="json").status_code, 400)

    def test_post_stops_at_the_tracking_limit(self):
        with mock.patch.object(keyword_ranks, "MAX_TRACKED", 2):
            res = self.client.post(self.url, {"keyword": "one more"}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_delete_removes_the_keyword_and_its_history(self):
        KeywordRank.objects.create(keyword=self.shoes, position=4)
        res = self.client.delete(self.url, {"keyword": "running shoes"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(BrandKeyword.objects.filter(pk=self.shoes.pk).exists())
        self.assertEqual(KeywordRank.objects.count(), 0)

    def test_refresh_checks_google_and_returns_the_new_rows(self):
        refresh = reverse("analyzer:keyword-ranks-refresh", kwargs={"slug": self.run.slug})
        with mock.patch.object(keyword_ranks, "fetch_serper", return_value=serp("acme.example")):
            body = self.client.post(refresh).json()
        self.assertEqual(body["keywords"][0]["position"], 1)


class UnpaidAccountTests(KeywordCase):
    """An unpaid account sees the first keywords for real and the rest masked by the server."""

    def test_only_the_first_rows_are_real(self):
        for word in ("trail shoes", "rain jackets", "hiking poles"):
            BrandKeyword.objects.create(organization=self.org, keyword=word)
        url = reverse("analyzer:keyword-ranks", kwargs={"slug": self.run.slug})
        with mock.patch.dict("os.environ", {"SUBSCRIPTION_REQUIRED": "true"}):
            body = APIClient().get(url).json()
        words = [row["keyword"] for row in body["keywords"]]
        self.assertEqual(words[:3], ["running shoes", "wool socks", "trail shoes"])
        self.assertNotIn("rain jackets", words)
        self.assertNotIn("hiking poles", words)
        self.assertTrue(all(row.get("locked") for row in body["keywords"][3:]))
        self.assertEqual(body["summary"]["tracked"], 5)
