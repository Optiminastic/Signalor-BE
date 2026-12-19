"""Console "Continue with Google": Google proves the email, the staff row decides access."""

from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse
from google.auth import exceptions as google_exceptions
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.admin_console.models import AdminAuditLog
from apps.admin_console.services.tokens import resolve_token

CLIENT_ID = "console-client.apps.googleusercontent.com"
VERIFY = "apps.admin_console.services.google_login.google_id_token.verify_oauth2_token"


def _claims(email="staff@optiminastic.com", verified=True):
    return {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "email": email,
        "email_verified": verified,
    }


@override_settings(ADMIN_CONSOLE_GOOGLE_CLIENT_IDS=[CLIENT_ID])
class GoogleLoginTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.url = reverse("admin_console:login-google")
        self.staff = User.objects.create_user(
            username="staff", email="Staff@Optiminastic.com", password="correct-horse-battery", is_staff=True
        )

    def _post(self, credential="google-token"):
        return self.client.post(self.url, {"credential": credential}, format="json")

    def test_staff_google_account_gets_a_console_token(self):
        with mock.patch(VERIFY, return_value=_claims()) as verify:
            res = self._post()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(resolve_token(res.json()["token"]), self.staff)
        # Only tokens issued to our own client are accepted.
        self.assertEqual(verify.call_args.kwargs["audience"], [CLIENT_ID])
        log = AdminAuditLog.objects.get(action="login")
        self.assertEqual(log.detail, {"method": "google"})

    def test_a_customer_google_account_is_refused(self):
        User.objects.create_user(username="cust", email="owner@acme.com", password="x" * 12)
        with mock.patch(VERIFY, return_value=_claims("owner@acme.com")):
            res = self._post()
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.json()["code"], "not_staff")
        self.assertTrue(AdminAuditLog.objects.filter(action="login_failed", target="owner@acme.com").exists())

    def test_an_unknown_google_account_is_refused(self):
        with mock.patch(VERIFY, return_value=_claims("stranger@gmail.com")):
            self.assertEqual(self._post().status_code, 401)

    def test_removed_or_inactive_staff_are_refused(self):
        for change in ({"is_staff": False}, {"is_active": False}):
            User.objects.filter(pk=self.staff.pk).update(**{"is_staff": True, "is_active": True, **change})
            with mock.patch(VERIFY, return_value=_claims()):
                self.assertEqual(self._post().status_code, 401, change)

    def test_an_unverified_google_email_is_refused(self):
        with mock.patch(VERIFY, return_value=_claims(verified=False)):
            self.assertEqual(self._post().status_code, 401)

    def test_a_bad_or_foreign_token_is_refused(self):
        # verify_oauth2_token raises ValueError for a bad signature, expiry or wrong client.
        with mock.patch(VERIFY, side_effect=ValueError("Token has wrong audience")):
            self.assertEqual(self._post().status_code, 401)
        self.assertFalse(AdminAuditLog.objects.filter(action="login").exists())

    def test_google_unreachable_is_503(self):
        with mock.patch(VERIFY, side_effect=google_exceptions.TransportError("down")):
            self.assertEqual(self._post().status_code, 503)

    def test_missing_credential_is_400(self):
        self.assertEqual(self.client.post(self.url, {}, format="json").status_code, 400)

    @override_settings(ADMIN_CONSOLE_GOOGLE_CLIENT_IDS=[])
    def test_switched_off_without_a_client_id(self):
        with mock.patch(VERIFY) as verify:
            res = self._post()
        self.assertEqual(res.status_code, 503)
        verify.assert_not_called()


class LastSignInTests(TestCase):
    """People with access → "Last sign-in" is filled in by every sign-in method."""

    def setUp(self):
        self.client = APIClient()
        self.staff = User.objects.create_user(
            username="staff", email="staff@optiminastic.com", password="correct-horse-battery", is_staff=True
        )

    def test_a_password_sign_in_is_recorded(self):
        res = self.client.post(
            reverse("admin_console:login"),
            {"identifier": "staff", "password": "correct-horse-battery"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        self.staff.refresh_from_db()
        self.assertIsNotNone(self.staff.last_login)
        self.assertEqual(AdminAuditLog.objects.get(action="login").detail, {"method": "password"})

    @override_settings(ADMIN_CONSOLE_GOOGLE_CLIENT_IDS=[CLIENT_ID])
    def test_a_google_sign_in_is_recorded(self):
        with mock.patch(VERIFY, return_value=_claims()):
            res = self.client.post(reverse("admin_console:login-google"), {"credential": "t"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.staff.refresh_from_db()
        self.assertIsNotNone(self.staff.last_login)
