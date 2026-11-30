"""Crawler Logs returns the org's ingest token, a write credential: anyone holding it
can post crawler hits for that brand. It must never reach another brand's caller.

Regression for an unscoped lookup: the view fetched the run by slug alone, so a
signed-in customer could read another brand's logs and token by pasting its slug.
"""

from unittest import mock

from django.test import TestCase, override_settings

from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization

OWNER = "owner@acme.com"


class CrawlerLogsScopeTests(TestCase):
    def setUp(self):
        org = Organization.objects.create(name="Acme", owner_email=OWNER, url="https://acme.com")
        self.run = AnalysisRun.objects.create(url="https://acme.com", organization=org, email=OWNER)
        self.path = f"/api/analyzer/runs/s/{self.run.slug}/crawler-logs/"

    def _get(self, email):
        with mock.patch("core.auth.identity.verified_email", return_value=email):
            return self.client.get(self.path)

    @override_settings(REQUIRE_VERIFIED_IDENTITY=False)
    def test_the_owner_gets_their_logs_and_token(self):
        resp = self._get(OWNER)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ingest_token"])

    @override_settings(REQUIRE_VERIFIED_IDENTITY=False)
    def test_another_brands_caller_gets_404_and_no_token(self):
        resp = self._get("attacker@evil.com")
        self.assertEqual(resp.status_code, 404)
        self.assertNotIn("ingest_token", resp.json())

    @override_settings(REQUIRE_VERIFIED_IDENTITY=True)
    def test_anonymous_callers_are_refused_once_identity_is_required(self):
        # 401, or 503 where the deployment has no JWT keys configured: refused either way.
        resp = self._get(None)
        self.assertIn(resp.status_code, (401, 503))
        self.assertNotIn("ingest_token", resp.json())
