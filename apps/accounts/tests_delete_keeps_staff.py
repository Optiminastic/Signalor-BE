"""Deleting a customer account on signalor.ai must not delete that person's staff
(admin.signalor.ai) account: both live on the one User row for their email."""

from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.delete_codes import ACCOUNT_PURPOSE, issue_code
from apps.accounts.models import Subscription, User
from apps.admin_console.services.tokens import authenticate_staff
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

PASSWORD = "correct-horse-battery"
URL = "/api/account/delete/"


class DeleteAccountKeepsStaffTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def _delete(self, email):
        body = {"confirm": "delete my account", "code": issue_code(email, ACCOUNT_PURPOSE)}
        with signed_in(email):
            return self.client.post(URL, body, format="json")

    def test_staff_keep_console_access_after_deleting_their_customer_account(self):
        email = "tech9@optiminastic.com"
        staff = User.objects.create_user(
            username="sahil", email=email, password=PASSWORD, is_staff=True, is_superuser=True
        )
        User.objects.filter(pk=staff.pk).update(
            phone_number="+911234567890", profile_photo_key="photos/x.png"
        )
        Subscription.objects.create(email=email, plan="starter", status="active")
        Organization.objects.create(name="Mine", url="https://mine.com", slug="mine", owner_email=email)

        res = self._delete(email)

        self.assertEqual(res.status_code, 200, res.content)
        # The customer side is gone...
        self.assertFalse(Subscription.objects.filter(email=email).exists())
        self.assertFalse(Organization.objects.filter(owner_email=email).exists())
        # ...but the console account stays, with its role and password, so they can still sign in.
        kept = User.objects.get(pk=staff.pk)
        self.assertTrue(kept.is_staff and kept.is_superuser)
        self.assertEqual((kept.phone_number, kept.profile_photo_key), ("", ""))
        self.assertEqual(authenticate_staff(email, PASSWORD), kept)

    def test_a_customer_account_is_still_deleted_completely(self):
        email = "owner@acme.com"
        User.objects.create_user(username=email, email=email, password=PASSWORD)
        res = self._delete(email)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertFalse(User.objects.filter(email=email).exists())

    def test_removed_staff_are_deleted_like_customers(self):
        email = "former@optiminastic.com"
        User.objects.create_user(username="former", email=email, password=PASSWORD, is_staff=False)
        self.assertEqual(self._delete(email).status_code, 200)
        self.assertFalse(User.objects.filter(email=email).exists())
