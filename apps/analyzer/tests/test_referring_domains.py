"""Referring domains: parsing, the per-brand cache, and who may read or refresh.

Run: python manage.py test apps.analyzer.tests.test_referring_domains
"""

from datetime import timedelta
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, ReferringDomainsSnapshot
from apps.analyzer.services import referring_domains
from apps.integrations.services import dataforseo
from apps.integrations.services.dataforseo import DataForSEOError, DataForSEONotConfigured
from apps.organizations.models import Organization

OWNER = "owner@bandra.example"
FETCH = "apps.analyzer.services.referring_domains.fetch_backlink_profile"
PROFILE = {
    "summary": {"rank": 310, "backlinks": 1200, "referring_domains": 85},
    "domains": [{"domain": "cntraveller.in", "rank": 520, "backlinks": 3, "linking_pages": 2}],
}


def envelope(result: dict) -> dict:
    return {"status_code": 20000, "tasks": [{"status_code": 20000, "result": [result]}]}


class ProfileParsingTests(SimpleTestCase):
    def test_reads_summary_and_domains_and_tolerates_missing_fields(self):
        summary = envelope(
            {"rank": 310, "backlinks": 1200, "referring_domains": 85, "backlinks_spam_score": None}
        )
        domains = envelope(
            {
                "items": [
                    {
                        "domain": "cntraveller.in",
                        "rank": 520,
                        "backlinks": 3,
                        "referring_pages": 2,
                        "first_seen": "2026-01-02 10:00:00 +00:00",
                    },
                    {"domain": "", "rank": 1},
                    {"domain": "blog.example", "rank": None},
                ]
            }
        )
        with mock.patch.object(dataforseo, "_post", side_effect=[summary, domains]) as post:
            profile = dataforseo.fetch_backlink_profile("https://www.bandra.example/")
        self.assertEqual(post.call_args_list[0].args[1][0]["target"], "bandra.example")
        self.assertEqual(profile["summary"]["referring_domains"], 85)
        self.assertEqual(profile["summary"]["spam_score"], 0)
        self.assertEqual([d["domain"] for d in profile["domains"]], ["cntraveller.in", "blog.example"])
        self.assertEqual(profile["domains"][0]["linking_pages"], 2)
        self.assertEqual(profile["domains"][1]["rank"], 0)


class ReferringDomainsApiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://www.bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url="https://www.bandra.example/", email=OWNER, status="complete"
        )
        self.client = APIClient()
        self.endpoint = f"/api/analyzer/runs/s/{self.run.slug}/backlinks/referring-domains/"

    def get(self, email=OWNER):
        return self.client.get(self.endpoint, {"email": email})

    def test_first_read_fetches_then_serves_the_saved_copy(self):
        with mock.patch(FETCH, return_value=PROFILE) as fetch:
            first = self.get()
            second = self.get()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data["domain"], "bandra.example")
        self.assertFalse(first.data["cached"])
        self.assertTrue(second.data["cached"])
        self.assertEqual(fetch.call_count, 1)

    def test_refresh_fetches_again(self):
        ReferringDomainsSnapshot.objects.create(
            organization=self.org, domain="bandra.example", summary={}, domains=[]
        )
        with mock.patch(FETCH, return_value=PROFILE) as fetch:
            res = self.client.post(self.endpoint, {"email": OWNER}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(res.data["summary"]["referring_domains"], 85)

    def test_stale_copy_is_refetched(self):
        snap = ReferringDomainsSnapshot.objects.create(organization=self.org, domain="bandra.example")
        ReferringDomainsSnapshot.objects.filter(pk=snap.pk).update(
            synced_at=timezone.now() - referring_domains.CACHE_TTL - timedelta(hours=1)
        )
        with mock.patch(FETCH, return_value=PROFILE) as fetch:
            self.get()
        self.assertEqual(fetch.call_count, 1)

    def test_upstream_failure_serves_the_saved_copy(self):
        snap = ReferringDomainsSnapshot.objects.create(
            organization=self.org, domain="bandra.example", domains=[{"domain": "a.example"}]
        )
        ReferringDomainsSnapshot.objects.filter(pk=snap.pk).update(
            synced_at=timezone.now() - timedelta(days=30)
        )
        with mock.patch(FETCH, side_effect=DataForSEOError("402")):
            res = self.get()
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.data["cached"])

    def test_upstream_failure_without_a_copy_is_a_clear_error(self):
        with mock.patch(FETCH, side_effect=DataForSEOError("500")):
            res = self.get()
        self.assertEqual(res.status_code, 502)
        self.assertNotIn("500", res.data["detail"])

    def test_not_configured_is_503(self):
        with mock.patch(FETCH, side_effect=DataForSEONotConfigured("no creds")):
            res = self.get()
        self.assertEqual(res.status_code, 503)

    def test_another_account_gets_404_and_nothing_is_fetched(self):
        with mock.patch(FETCH, return_value=PROFILE) as fetch:
            read = self.get(email="stranger@example.com")
            refresh = self.client.post(self.endpoint, {"email": "stranger@example.com"}, format="json")
        self.assertEqual(read.status_code, 404)
        self.assertEqual(refresh.status_code, 404)
        fetch.assert_not_called()
