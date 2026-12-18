"""Emailed one-time codes that gate deleting an account.

Run: manage.py test apps.accounts.tests_delete_codes --settings=config.settings.test
"""

import re
from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts import delete_codes
from apps.accounts.delete_codes import (
    ACCOUNT_PURPOSE,
    MAX_ATTEMPTS,
    CodeThrottled,
    issue_code,
    org_purpose,
    verify_and_consume,
)
from apps.accounts.models import DeletionCode
from apps.organizations.models import Organization

EMAIL = "owner@example.test"
OTHER = "other@example.test"
CONFIRM = "delete my account"


def wrong_code(code: str) -> str:
    return "000000" if code != "000000" else "111111"


def emailed_code() -> str:
    return re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)


class CodeLogicTests(TestCase):
    def test_the_right_code_works_once(self):
        code = issue_code(EMAIL, ACCOUNT_PURPOSE)
        self.assertTrue(verify_and_consume(EMAIL, ACCOUNT_PURPOSE, code))
        self.assertFalse(verify_and_consume(EMAIL, ACCOUNT_PURPOSE, code))

    def test_only_a_hash_is_stored(self):
        code = issue_code(EMAIL, ACCOUNT_PURPOSE)
        row = DeletionCode.objects.get()
        self.assertNotIn(code, (row.code_hash, row.purpose, row.email))
        self.assertEqual(len(row.code_hash), 64)

    def test_a_code_is_six_digits(self):
        self.assertRegex(issue_code(EMAIL, ACCOUNT_PURPOSE), r"^\d{6}$")

    def test_blank_and_wrong_codes_fail(self):
        code = issue_code(EMAIL, ACCOUNT_PURPOSE)
        for bad in ("", "   ", None, wrong_code(code)):
            with self.subTest(code=bad):
                self.assertFalse(verify_and_consume(EMAIL, ACCOUNT_PURPOSE, bad))

    def test_too_many_wrong_guesses_lock_the_code_even_for_the_right_one(self):
        code = issue_code(EMAIL, ACCOUNT_PURPOSE)
        for _ in range(MAX_ATTEMPTS):
            verify_and_consume(EMAIL, ACCOUNT_PURPOSE, wrong_code(code))
        self.assertFalse(verify_and_consume(EMAIL, ACCOUNT_PURPOSE, code))

    def test_an_expired_code_fails(self):
        code = issue_code(EMAIL, ACCOUNT_PURPOSE)
        DeletionCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertFalse(verify_and_consume(EMAIL, ACCOUNT_PURPOSE, code))

    def test_a_code_opens_only_what_it_was_issued_for(self):
        code = issue_code(EMAIL, org_purpose(1))
        self.assertFalse(verify_and_consume(EMAIL, org_purpose(2), code))
        self.assertFalse(verify_and_consume(EMAIL, ACCOUNT_PURPOSE, code))
        self.assertFalse(verify_and_consume(OTHER, org_purpose(1), code))
        self.assertTrue(verify_and_consume(EMAIL, org_purpose(1), code))

    def test_a_new_code_replaces_the_old_one(self):
        old = issue_code(EMAIL, ACCOUNT_PURPOSE)
        DeletionCode.objects.update(created_at=timezone.now() - delete_codes.RESEND_GAP * 2)
        new = issue_code(EMAIL, ACCOUNT_PURPOSE)
        self.assertFalse(verify_and_consume(EMAIL, ACCOUNT_PURPOSE, old))
        self.assertTrue(verify_and_consume(EMAIL, ACCOUNT_PURPOSE, new))

    def test_asking_again_straight_away_is_throttled_with_a_wait_time(self):
        issue_code(EMAIL, ACCOUNT_PURPOSE)
        with self.assertRaises(CodeThrottled) as caught:
            issue_code(EMAIL, ACCOUNT_PURPOSE)
        self.assertGreater(caught.exception.retry_after, 0)

    def test_an_hourly_cap_stops_a_slow_trickle(self):
        for _ in range(delete_codes.MAX_PER_HOUR):
            issue_code(EMAIL, ACCOUNT_PURPOSE)
            DeletionCode.objects.update(created_at=timezone.now() - delete_codes.RESEND_GAP * 2)
        with self.assertRaises(CodeThrottled):
            issue_code(EMAIL, ACCOUNT_PURPOSE)


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class DeleteAccountApiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.test", owner_email=EMAIL)

    def request_code(self, email: str = EMAIL):
        return self.client.post(
            "/api/account/delete/code/", {"email": email}, content_type="application/json"
        )

    def delete(self, **body):
        payload = {"email": EMAIL, "confirm": CONFIRM, **body}
        return self.client.post("/api/account/delete/", payload, content_type="application/json")

    def test_requesting_a_code_emails_it_to_the_account_owner_only(self):
        self.assertEqual(self.request_code().status_code, 202)
        self.assertEqual([m.to for m in mail.outbox], [[EMAIL]])
        self.assertRegex(mail.outbox[0].body, r"\b\d{6}\b")
        self.assertIn("signalor.ai", mail.outbox[0].subject)

    def test_an_email_that_could_not_be_sent_is_a_503_not_a_false_success(self):
        with patch("apps.accounts.delete_codes.send_mail", return_value=0):
            response = self.request_code()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "delete_code_email_failed")
        # The undelivered code is gone: it cannot be guessed, and it does not use up
        # the hourly allowance or the wait before the next try.
        self.assertEqual(DeletionCode.objects.count(), 0)
        self.assertEqual(self.request_code().status_code, 202)

    def test_a_second_request_inside_the_wait_is_429_and_sends_nothing(self):
        self.request_code()
        response = self.request_code()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["code"], "delete_code_throttled")
        self.assertEqual(len(mail.outbox), 1)

    def test_delete_without_a_code_is_refused_and_deletes_nothing(self):
        response = self.delete()
        self.assertEqual((response.status_code, response.json()["code"]), (400, "delete_code_required"))
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())

    def test_delete_with_a_wrong_code_is_refused_and_deletes_nothing(self):
        self.request_code()
        response = self.delete(code=wrong_code(emailed_code()))
        self.assertEqual((response.status_code, response.json()["code"]), (400, "delete_code_invalid"))
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())

    def test_delete_with_the_emailed_code_removes_the_account_data(self):
        self.request_code()
        response = self.delete(code=emailed_code())
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Organization.objects.filter(pk=self.org.pk).exists())
        self.assertFalse(DeletionCode.objects.filter(email=EMAIL).exists())

    def test_the_typed_phrase_is_still_required(self):
        self.request_code()
        response = self.delete(code=emailed_code(), confirm="nope")
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())

    def test_someone_elses_code_does_not_delete_this_account(self):
        self.client.post("/api/account/delete/code/", {"email": OTHER}, content_type="application/json")
        response = self.delete(code=emailed_code())
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())
