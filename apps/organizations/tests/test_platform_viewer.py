"""Platform viewers: Signalor staff reading any customer's dashboard, read-only.

Real Ed25519-signed tokens go through the real authentication class and real
endpoints; only the JWKS fetch is replaced. What matters:
- a listed viewer can read a customer's data by naming the owner in the header;
- every change request in that mode is refused (403) and changes nothing;
- the header does nothing for anyone not listed (403), nor without a login;
- the all-brands list is for viewers only.
"""

import time
from types import SimpleNamespace
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.organizations.models import Organization
from core.auth import jwt as auth

VIEWER = "signalor@optiminastic.com"
OWNER = "owner@customer.test"
OTHER = "someone@else.test"
JWKS = "https://app.example.com/api/auth/jwks"


@override_settings(
    BETTER_AUTH_JWKS_URL=JWKS,
    BETTER_AUTH_ISSUER="",
    BETTER_AUTH_AUDIENCE="",
    PLATFORM_VIEWER_EMAILS=[VIEWER],
)
class PlatformViewerTests(TestCase):
    def setUp(self):
        auth._jwks_clients.clear()
        self.key = Ed25519PrivateKey.generate()
        patcher = patch.object(auth, "_client")
        client = patcher.start()
        self.addCleanup(patcher.stop)
        client.return_value.get_signing_key_from_jwt.return_value = SimpleNamespace(key=self.key.public_key())
        self.org = Organization.objects.create(name="Acme", url="https://acme.test", owner_email=OWNER)
        Organization.objects.create(name="Other", url="https://other.test", owner_email=OTHER)

    def _client(self, email: str, view_as: str = "") -> APIClient:
        token = jwt.encode(
            {"email": email, "sub": "u", "exp": int(time.time()) + 60}, self.key, algorithm="EdDSA"
        )
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if view_as:
            headers["HTTP_X_VIEW_AS_OWNER"] = view_as
        api = APIClient()
        api.credentials(**headers)
        return api

    def test_viewer_reads_a_customer_as_its_owner(self):
        response = self._client(VIEWER, view_as=OWNER).get("/api/organizations/", {"email": OWNER})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([o["name"] for o in response.json()], ["Acme"])

    def test_viewer_cannot_change_anything_while_viewing(self):
        api = self._client(VIEWER, view_as=OWNER)
        self.assertEqual(api.delete(f"/api/organizations/{self.org.pk}/").status_code, 403)
        self.assertEqual(api.patch(f"/api/organizations/{self.org.pk}/", {"name": "x"}).status_code, 403)
        self.org.refresh_from_db()
        self.assertEqual(self.org.name, "Acme")

    def test_header_from_a_non_viewer_is_refused(self):
        response = self._client(OTHER, view_as=OWNER).get("/api/organizations/", {"email": OWNER})
        self.assertEqual(response.status_code, 403)

    def test_header_without_a_login_grants_nothing(self):
        api = APIClient()
        api.credentials(HTTP_X_VIEW_AS_OWNER=OWNER)
        self.assertEqual(api.delete(f"/api/organizations/{self.org.pk}/").status_code, 401)
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())

    def test_viewer_without_the_header_is_an_ordinary_user(self):
        response = self._client(VIEWER).delete(f"/api/organizations/{self.org.pk}/")
        self.assertIn(response.status_code, (403, 404))
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())

    def test_all_brands_list_is_for_viewers_only(self):
        body = self._client(VIEWER).get("/api/organizations/platform/").json()
        self.assertTrue(body["viewer"])
        self.assertEqual({b["owner_email"] for b in body["brands"]}, {OWNER, OTHER})
        searched = self._client(VIEWER).get("/api/organizations/platform/", {"q": "customer"}).json()
        self.assertEqual([b["name"] for b in searched["brands"]], ["Acme"])
        self.assertEqual(
            self._client(OTHER).get("/api/organizations/platform/").json(), {"viewer": False, "brands": []}
        )
        self.assertEqual(APIClient().get("/api/organizations/platform/").status_code, 401)

    def test_all_brands_list_pages(self):
        for i in range(28):
            Organization.objects.create(
                name=f"Brand {i}", url=f"https://b{i}.test", owner_email=f"o{i}@c.test"
            )
        api = self._client(VIEWER)
        first = api.get("/api/organizations/platform/", {"page": 1, "page_size": 25}).json()
        second = api.get("/api/organizations/platform/", {"page": 2, "page_size": 25}).json()
        self.assertEqual((first["total"], len(first["brands"]), len(second["brands"])), (30, 25, 5))
        ids = [b["id"] for b in first["brands"] + second["brands"]]
        self.assertEqual(len(set(ids)), 30)
        unpaged = api.get("/api/organizations/platform/", {"page_size": 7}).json()
        self.assertEqual(len(unpaged["brands"]), 30)

    @override_settings(PLATFORM_VIEWER_EMAILS=[])
    def test_nobody_is_a_viewer_unless_listed(self):
        self.assertEqual(self._client(VIEWER, view_as=OWNER).get("/api/organizations/").status_code, 403)
        self.assertFalse(self._client(VIEWER).get("/api/organizations/platform/").json()["viewer"])
