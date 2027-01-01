"""Deleting a customer from the console removes the customer, never a staff login.

Without a broker the background job runs inside the request, so these tests see it finished."""

from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import Subscription, User
from apps.admin_console.models import AdminAuditLog
from apps.admin_console.services import delete_user
from apps.admin_console.services.tokens import authenticate_staff, issue_token
from apps.organizations.exceptions import OrganizationDeletionBlocked
from apps.organizations.models import Organization

CUSTOMER = "owner@acme.com"
ADMIN = "admin@optiminastic.com"
PASSWORD = "correct-horse-battery"
MEMORY_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
TASK = "apps.admin_console.celery_tasks.delete_customer_task"


@override_settings(CACHES=MEMORY_CACHE, CELERY_TASK_ALWAYS_EAGER=True)
class DeleteUserTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.admin = self._staff("admin", ADMIN, is_superuser=True)
        self.client = self._client(self.admin)
        User.objects.create_user(username=CUSTOMER, email=CUSTOMER, password=PASSWORD)
        self._customer_data(CUSTOMER)

    def _staff(self, username, email, **extra):
        return User.objects.create_user(
            username=username, email=email, password=PASSWORD, is_staff=True, **extra
        )

    def _client(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(user)}")
        return client

    def _customer_data(self, email):
        Subscription.objects.create(email=email, plan="starter", status="active")
        Organization.objects.create(name="Acme", url="https://acme.com", slug=email[:5], owner_email=email)

    def _delete(self, email=CUSTOMER, client=None, **body):
        payload = {"confirm": email, "reason": "asked us to", **body}
        return (client or self.client).post(
            reverse("admin_console:user-delete", args=[email]), payload, format="json"
        )

    def _still_there(self, email=CUSTOMER):
        return Organization.objects.filter(owner_email=email).exists()

    def test_the_customer_is_deleted_and_it_is_logged(self):
        res = self._delete()
        self.assertEqual(res.status_code, 202, res.content)
        self.assertEqual(res.json()["state"], "done")
        self.assertFalse(User.objects.filter(email=CUSTOMER).exists())
        self.assertFalse(Subscription.objects.filter(email=CUSTOMER).exists())
        self.assertFalse(self._still_there())
        row = AdminAuditLog.objects.get(action="account_deleted")
        self.assertEqual(
            (row.actor_email, row.target, row.detail["reason"]), (ADMIN, CUSTOMER, "asked us to")
        )

    def test_an_admin_who_deletes_their_own_customer_account_can_still_sign_in(self):
        self._customer_data(ADMIN)
        res = self._delete(ADMIN)
        self.assertEqual(res.status_code, 202, res.content)
        self.assertFalse(self._still_there(ADMIN))
        self.assertEqual(authenticate_staff(ADMIN, PASSWORD), self.admin)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_superuser)
        self.assertEqual(self.client.get(reverse("admin_console:me")).status_code, 200)

    def test_other_accounts_are_left_alone(self):
        self._customer_data("other@shop.com")
        self._delete()
        self.assertTrue(self._still_there("other@shop.com"))

    def test_only_admins_can_delete(self):
        staff = self._client(self._staff("helper", "helper@optiminastic.com"))
        self.assertEqual(self._delete(client=staff).status_code, 403)
        self.assertEqual(self._delete(client=APIClient()).status_code, 401)
        self.assertTrue(self._still_there())

    def test_the_email_must_be_typed_and_a_reason_given(self):
        self.assertEqual(self._delete(confirm="someone@else.com").status_code, 400)
        self.assertEqual(self._delete(reason="").status_code, 400)
        self.assertTrue(self._still_there())

    def test_a_running_paid_subscription_must_be_cancelled_first(self):
        sub = Subscription.objects.filter(email=CUSTOMER)
        sub.update(payment_subscription_id="sub_1")
        res = self._delete()
        self.assertEqual(res.status_code, 409)
        self.assertIn("Dodo", res.json()["detail"])
        self.assertTrue(self._still_there())
        sub.update(cancel_at_period_end=True)
        self.assertEqual(self._delete().status_code, 202)

    def _state(self, client=None, email=CUSTOMER):
        return (client or self.client).get(reverse("admin_console:user-deletion", args=[email]))

    def _row(self):
        rows = self.client.get(reverse("admin_console:users")).json()["results"]
        return next((r for r in rows if r["email"] == CUSTOMER), None)

    def _delete_that_raises(self, error):
        with mock.patch("apps.admin_console.services.delete_user.delete_account_data", side_effect=error):
            self.assertEqual(self._delete().status_code, 202)
        self.assertFalse(AdminAuditLog.objects.filter(action="account_deleted").exists())
        return self._state().json()

    def test_a_busy_brand_stops_the_deletion_and_the_list_says_why(self):
        state = self._delete_that_raises(OrganizationDeletionBlocked({"error": "busy"}))
        self.assertEqual((state["state"], state["error"]), ("failed", delete_user.BUSY))
        self.assertEqual(self._row()["deletion"]["error"], delete_user.BUSY)
        self.assertEqual(self._delete().json()["state"], "done")

    def test_a_crash_is_reported_without_its_details(self):
        state = self._delete_that_raises(RuntimeError("secret table name"))
        self.assertEqual((state["state"], state["error"]), ("failed", delete_user.CRASHED))

    def test_the_page_gets_its_answer_before_the_delete_runs(self):
        with mock.patch(f"{TASK}.delay") as queued:
            self.assertEqual(self._delete().json()["state"], "running")
            self.assertEqual(self._delete().json()["state"], "running")
        queued.assert_called_once_with(CUSTOMER, ADMIN, "asked us to", "127.0.0.1")
        self.assertTrue(self._still_there())
        self.assertEqual(self._row()["deletion"]["state"], "running")
        delete_user.run_deletion(*queued.call_args.args)
        self.assertEqual(self._state().json()["state"], "done")
        self.assertIsNone(self._row())
        self.assertEqual(AdminAuditLog.objects.get(action="account_deleted").ip_address, "127.0.0.1")

    def test_a_late_second_job_leaves_a_new_account_alone(self):
        self._delete()
        self._customer_data(CUSTOMER)
        delete_user.run_deletion(CUSTOMER, ADMIN, "asked us to", None)
        self.assertTrue(self._still_there())

    def test_a_queue_that_is_down_is_said_at_once(self):
        with mock.patch(f"{TASK}.delay", side_effect=ConnectionError("down")):
            self.assertEqual(self._delete().status_code, 503)
        self.assertEqual(self._state().json()["state"], "none")
        self.assertTrue(self._still_there())

    def test_only_admins_can_follow_a_deletion(self):
        staff = self._client(self._staff("helper", "helper@optiminastic.com"))
        self.assertEqual(self._state(staff).status_code, 403)
        self.assertEqual(self._state(APIClient()).status_code, 401)

    def test_an_unknown_email_is_not_found(self):
        self.assertEqual(self._delete("nobody@nowhere.com").status_code, 404)
