"""Console "Continue with email": a one-time, 15-minute sign-in link for active staff."""

import re
from unittest import mock

from django.core import mail, signing
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.admin_console.models import AdminAuditLog
from apps.admin_console.services import email_link
from apps.admin_console.services.tokens import resolve_token

PASSWORD = "correct-horse-battery"


@override_settings(ADMIN_CONSOLE_URL="https://admin.signalor.ai")
class EmailLinkTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.ask_url = reverse("admin_console:login-email-link")
        self.redeem_url = reverse("admin_console:login-email-link-redeem")
        self.staff = User.objects.create_user(
            username="staff", email="Staff@Optiminastic.com", password=PASSWORD, is_staff=True
        )

    def _ask(self, email):
        return self.client.post(self.ask_url, {"email": email}, format="json")

    def _token_from_email(self):
        link = re.search(r"https://admin\.signalor\.ai/login/link\?token=(\S+)", mail.outbox[-1].body)
        self.assertIsNotNone(link, mail.outbox[-1].body)
        return link.group(1)

    def _redeem(self, token):
        return self.client.post(self.redeem_url, {"token": token}, format="json")

    def test_staff_get_a_link_that_signs_them_in(self):
        res = self._ask("staff@optiminastic.com")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(mail.outbox[-1].to, [self.staff.email])
        signed_in = self._redeem(self._token_from_email())
        self.assertEqual(signed_in.status_code, 200, signed_in.content)
        self.assertEqual(resolve_token(signed_in.json()["token"]), self.staff)
        self.assertEqual(AdminAuditLog.objects.get(action="login").detail, {"method": "email_link"})
        # "Last sign-in" is filled in now.
        self.staff.refresh_from_db()
        self.assertIsNotNone(self.staff.last_login)

    def test_a_link_works_only_once(self):
        self._ask("staff@optiminastic.com")
        token = self._token_from_email()
        self.assertEqual(self._redeem(token).status_code, 200)
        again = self._redeem(token)
        self.assertEqual(again.status_code, 401)
        self.assertEqual(again.json()["code"], "link_invalid")

    def test_customers_and_strangers_get_the_same_answer_and_no_email(self):
        User.objects.create_user(username="cust", email="owner@acme.com", password=PASSWORD)
        for email in ("owner@acme.com", "stranger@gmail.com"):
            res = self._ask(email)
            self.assertEqual((res.status_code, res.json()), (200, {"sent": True}), email)
        self.assertEqual(len(mail.outbox), 0)

    def test_inactive_or_removed_staff_get_no_email(self):
        for change in ({"is_staff": False}, {"is_active": False}):
            User.objects.filter(pk=self.staff.pk).update(**{"is_staff": True, "is_active": True, **change})
            self._ask("staff@optiminastic.com")
        self.assertEqual(len(mail.outbox), 0)

    def test_a_link_stops_working_once_access_is_removed(self):
        self._ask("staff@optiminastic.com")
        token = self._token_from_email()
        User.objects.filter(pk=self.staff.pk).update(is_staff=False)
        self.assertEqual(self._redeem(token).status_code, 401)

    def test_a_password_sign_in_retires_an_older_link(self):
        self._ask("staff@optiminastic.com")
        token = self._token_from_email()
        login = self.client.post(
            reverse("admin_console:login"), {"identifier": "staff", "password": PASSWORD}, format="json"
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(self._redeem(token).status_code, 401)

    def test_a_link_expires_after_15_minutes(self):
        token = email_link.make_token(self.staff)
        late = signing.loads(token, salt=email_link.SALT)  # sanity: it decodes
        self.assertEqual(late["u"], self.staff.pk)
        with mock.patch("django.core.signing.time.time", return_value=__import__("time").time() + 16 * 60):
            self.assertEqual(self._redeem(token).status_code, 401)

    def test_a_forged_or_garbled_token_is_refused_and_audited(self):
        forged = signing.dumps({"u": self.staff.pk, "h": "x", "l": ""}, salt="something-else")
        for token in (forged, "garbage"):
            self.assertEqual(self._redeem(token).status_code, 401)
        self.assertEqual(AdminAuditLog.objects.filter(action="login_failed").count(), 2)

    def test_a_bad_email_is_400(self):
        self.assertEqual(self._ask("not-an-email").status_code, 400)
