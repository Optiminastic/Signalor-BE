"""The staff activity feed: who may read it, and what it contains."""

import time
from types import SimpleNamespace
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import AccountProfile
from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization
from core.auth import jwt as auth

VIEWER = "signalor@optiminastic.com"
OWNER = "owner@customer.test"
URL = "/api/analyzer/platform/activity/"


@override_settings(
    BETTER_AUTH_JWKS_URL="https://app.example.com/api/auth/jwks",
    BETTER_AUTH_ISSUER="",
    BETTER_AUTH_AUDIENCE="",
    PLATFORM_VIEWER_EMAILS=[VIEWER],
)
class PlatformActivityTests(TestCase):
    def setUp(self):
        auth._jwks_clients.clear()
        self.key = Ed25519PrivateKey.generate()
        patcher = patch.object(auth, "_client")
        client = patcher.start()
        self.addCleanup(patcher.stop)
        client.return_value.get_signing_key_from_jwt.return_value = SimpleNamespace(key=self.key.public_key())
        AccountProfile.objects.create(email=OWNER)
        AccountProfile.objects.create(email=VIEWER)
        self.org = Organization.objects.create(name="Acme", url="https://acme.test", owner_email=OWNER)
        for state in (AnalysisRun.Status.COMPLETE, AnalysisRun.Status.FAILED, AnalysisRun.Status.CRAWLING):
            AnalysisRun.objects.create(organization=self.org, url=self.org.url, status=state)

    def _get(self, email: str = "", query: str = ""):
        api = APIClient()
        if email:
            token = jwt.encode(
                {"email": email, "sub": "u", "exp": int(time.time()) + 60}, self.key, algorithm="EdDSA"
            )
            api.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return api.get(f"{URL}{query}")

    def test_needs_a_login(self):
        self.assertEqual(self._get().status_code, 401)

    def test_refused_for_customers(self):
        self.assertEqual(self._get(OWNER).status_code, 403)

    def test_viewer_sees_signups_brands_and_analyses_newest_first(self):
        response = self._get(VIEWER)
        self.assertEqual(response.status_code, 200)
        events = response.json()["events"]
        kinds = {e["kind"] for e in events}
        self.assertEqual(kinds, {"signup", "brand", "analysis_done", "analysis_failed", "analysis_running"})
        self.assertEqual([e["at"] for e in events], sorted((e["at"] for e in events), reverse=True))
        brand_event = next(e for e in events if e["kind"] == "brand")
        self.assertEqual(brand_event["brand"]["owner_email"], OWNER)

    def test_staff_accounts_are_left_out(self):
        emails = {e["email"] for e in self._get(VIEWER).json()["events"]}
        self.assertNotIn(VIEWER, emails)

    def test_pages_through_everything_without_repeats(self):
        for i in range(30):
            AccountProfile.objects.create(email=f"user{i}@customer.test")
        first = self._get(VIEWER, "?page=1&page_size=25").json()
        second = self._get(VIEWER, "?page=2&page_size=25").json()
        self.assertEqual(first["total"], 35)  # 31 sign-ups, 1 brand, 3 analyses; staff left out
        self.assertEqual((len(first["events"]), len(second["events"])), (25, 10))
        self.assertEqual((first["page"], second["page"], first["page_size"]), (1, 2, 25))
        keys = [(e["kind"], e["at"], e["email"]) for e in first["events"] + second["events"]]
        self.assertEqual(len(set(keys)), 35)
        self.assertLessEqual(second["events"][0]["at"], first["events"][-1]["at"])

    def test_odd_page_sizes_fall_back_to_the_default(self):
        body = self._get(VIEWER, "?page=abc&page_size=7").json()
        self.assertEqual((body["page"], body["page_size"]), (1, 30))
