"""Team & access: invites, accepting, cancelling and removing access."""

from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.admin_console.models import AdminAuditLog, StaffInvite
from apps.admin_console.services.tokens import issue_token, resolve_token

PASSWORD = "Correct-Horse-Battery-9"
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def _client(user):
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(user)}")
    return c


@override_settings(ADMIN_CONSOLE_URL="https://console.test", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class _Base(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="boss", email="boss@optiminastic.com", password="x" * 12, is_staff=True, is_superuser=True
        )
        self.staff = User.objects.create_user(
            username="helper", email="helper@optiminastic.com", password="x" * 12, is_staff=True
        )
        self.as_admin = _client(self.admin)
        self.as_staff = _client(self.staff)

    def invite(self, email="new@optiminastic.com", role="staff"):
        res = self.as_admin.post(reverse("admin_console:team-invite"), {"email": email, "role": role}, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()

    @staticmethod
    def token_of(link: str) -> str:
        return link.rsplit("/", 1)[1]


class InviteTests(_Base):
    def test_admin_invites_and_the_link_is_emailed_once_and_stored_hashed(self):
        data = self.invite()
        self.assertTrue(data["link"].startswith("https://console.test/invite/"))
        self.assertTrue(data["emailed"])
        self.assertEqual(mail.outbox[0].to, ["new@optiminastic.com"])
        self.assertIn(data["link"], mail.outbox[0].body)
        invite = StaffInvite.objects.get()
        self.assertNotIn(self.token_of(data["link"]), invite.token_hash)
        self.assertEqual(len(invite.token_hash), 64)
        self.assertTrue(AdminAuditLog.objects.filter(action="staff_invited", target="new@optiminastic.com").exists())
        # The listing never carries the link.
        listing = self.as_admin.get(reverse("admin_console:team")).json()
        self.assertTrue(listing["can_manage"])
        self.assertNotIn("link", listing["invites"][0])

    def test_only_admins_can_invite_cancel_or_remove(self):
        res = self.as_staff.post(reverse("admin_console:team-invite"), {"email": "x@y.com"}, format="json")
        self.assertEqual(res.status_code, 403)
        invite_id = self.invite()["id"]
        url = reverse("admin_console:team-invite-revoke", args=[invite_id])
        self.assertEqual(self.as_staff.post(url, {"reason": "no"}, format="json").status_code, 403)
        url = reverse("admin_console:team-member-remove", args=[self.admin.pk])
        self.assertEqual(self.as_staff.post(url, {"reason": "no"}, format="json").status_code, 403)
        self.assertFalse(self.as_staff.get(reverse("admin_console:team")).json()["can_manage"])

    def test_team_needs_a_console_token(self):
        self.assertIn(APIClient().get(reverse("admin_console:team")).status_code, (401, 403))

    def test_current_staff_cannot_be_invited(self):
        res = self.as_admin.post(
            reverse("admin_console:team-invite"), {"email": "HELPER@optiminastic.com"}, format="json"
        )
        self.assertEqual(res.status_code, 400)

    def test_a_new_invite_replaces_the_open_one(self):
        first = self.invite()
        self.invite()
        res = APIClient().get(reverse("admin_console:invite-lookup", args=[self.token_of(first["link"])]))
        self.assertEqual(res.status_code, 404)

    def test_email_failure_still_returns_the_link(self):
        with mock.patch("apps.admin_console.services.team.send_mail", side_effect=RuntimeError("smtp")):
            data = self.invite()
        self.assertFalse(data["emailed"])
        self.assertIn("/invite/", data["link"])


class AcceptTests(_Base):
    def accept(self, token, **over):
        body = {"token": token, "username": "newbie", "name": "New Person", "password": PASSWORD, **over}
        return APIClient().post(reverse("admin_console:invite-accept"), body, format="json")

    def test_lookup_then_accept_creates_staff_and_signs_in(self):
        token = self.token_of(self.invite(role="admin")["link"])
        look = APIClient().get(reverse("admin_console:invite-lookup", args=[token])).json()
        self.assertEqual((look["email"], look["role"]), ("new@optiminastic.com", "admin"))
        res = self.accept(token)
        self.assertEqual(res.status_code, 201, res.content)
        user = User.objects.get(username="newbie")
        self.assertTrue(user.is_staff and user.is_superuser)
        self.assertEqual((user.email, user.first_name, user.last_name), ("new@optiminastic.com", "New", "Person"))
        self.assertEqual(resolve_token(res.json()["token"]), user)
        self.assertTrue(AdminAuditLog.objects.filter(action="invite_accepted", target="newbie").exists())

    def test_link_works_once(self):
        token = self.token_of(self.invite()["link"])
        self.assertEqual(self.accept(token).status_code, 201)
        self.assertEqual(self.accept(token, username="second").status_code, 404)

    def test_expired_and_cancelled_links_are_refused(self):
        token = self.token_of(self.invite()["link"])
        StaffInvite.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        res = self.accept(token)
        self.assertEqual(res.status_code, 404)
        self.assertIn("expired", res.json()["detail"])

        data = self.invite("other@optiminastic.com")
        self.as_admin.post(
            reverse("admin_console:team-invite-revoke", args=[data["id"]]), {"reason": "typo"}, format="json"
        )
        self.assertEqual(self.accept(self.token_of(data["link"])).status_code, 404)
        self.assertTrue(AdminAuditLog.objects.filter(action="invite_revoked").exists())

    def test_weak_password_and_taken_username_are_refused(self):
        token = self.token_of(self.invite()["link"])
        self.assertEqual(self.accept(token, password="password").status_code, 400)
        self.assertEqual(self.accept(token, username="helper").status_code, 400)
        self.assertEqual(self.accept(token, username="bad name!").status_code, 400)
        self.assertFalse(StaffInvite.objects.get().accepted_at)

    def test_garbage_token_is_404(self):
        self.assertEqual(APIClient().get(reverse("admin_console:invite-lookup", args=["nope"])).status_code, 404)

    @override_settings(CACHES=LOCMEM)
    def test_public_invite_endpoints_are_rate_limited_per_ip(self):
        from apps.admin_console.throttling import AdminLoginThrottle

        cache.clear()
        with mock.patch.object(AdminLoginThrottle, "THROTTLE_RATES", {"admin_login": "3/minute"}):
            codes = [
                APIClient().get(reverse("admin_console:invite-lookup", args=["x"])).status_code for _ in range(4)
            ]
        self.assertEqual(codes[-1], 429)


class RemoveAccessTests(_Base):
    def test_remove_revokes_their_sessions(self):
        token = issue_token(self.staff)
        res = self.as_admin.post(
            reverse("admin_console:team-member-remove", args=[self.staff.pk]), {"reason": "left"}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(resolve_token(token))
        self.staff.refresh_from_db()
        self.assertFalse(self.staff.is_staff)
        self.assertTrue(AdminAuditLog.objects.filter(action="access_removed", detail__reason="left").exists())

    def test_cannot_remove_yourself(self):
        url = reverse("admin_console:team-member-remove", args=[self.admin.pk])
        res = self.as_admin.post(url, {"reason": "x"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_staff and self.admin.is_superuser)

    def test_reason_is_required(self):
        url = reverse("admin_console:team-member-remove", args=[self.staff.pk])
        self.assertEqual(self.as_admin.post(url, {}, format="json").status_code, 400)


class RestoreAccessTests(_Base):
    def test_removed_member_is_restored_by_a_new_invite(self):
        self.as_admin.post(
            reverse("admin_console:team-member-remove", args=[self.staff.pk]), {"reason": "left"}, format="json"
        )
        token = self.token_of(self.invite("helper@optiminastic.com")["link"])
        look = APIClient().get(reverse("admin_console:invite-lookup", args=[token])).json()
        self.assertEqual(look["returning_username"], "helper")
        res = APIClient().post(
            reverse("admin_console:invite-accept"), {"token": token, "password": PASSWORD}, format="json"
        )
        self.assertEqual(res.status_code, 201, res.content)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.is_staff)
        self.assertEqual(self.staff.username, "helper")
        self.assertTrue(self.staff.check_password(PASSWORD))
        self.assertEqual(User.objects.filter(email="helper@optiminastic.com").count(), 1)
