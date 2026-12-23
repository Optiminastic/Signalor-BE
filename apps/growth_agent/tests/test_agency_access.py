"""
Who may use the Growth Agent for a brand: its owner, and admins of the agency that owns it.

Run: python manage.py test apps.growth_agent.tests.test_agency_access --settings=config.settings.test
"""

import time
from unittest import mock

from django.test import override_settings

from apps.accounts.models import AgencyMembership

from ..auth import has_growth_access, sign_request
from ..models import AgentMessage, GrowthProgram
from ..services import programs
from ..views import OWNER_ONLY_MESSAGE, GrowthBaseView
from .test_api import ENFORCE_LIMITS, OTHER_EMAIL, PRO_EMAIL, SECRET, GrowthApiTestCase

ADMIN_EMAIL = "admin@agency-team.com"
MEMBER_EMAIL = "member@agency-team.com"
INVITED_EMAIL = "invited@agency-team.com"
STAFF_EMAIL = "staff@signalor.ai"


def join(member: str, agency: str, role: str, status: str = AgencyMembership.Status.ACTIVE) -> None:
    AgencyMembership.objects.create(agency_email=agency, member_email=member, role=role, status=status)


class AgencyAccessBase(GrowthApiTestCase):
    """``PRO_EMAIL`` owns the brand (and pays for the plan); teammates are on its agency."""

    def setUp(self):
        super().setUp()
        join(ADMIN_EMAIL, PRO_EMAIL, AgencyMembership.Role.ADMIN)
        join(MEMBER_EMAIL, PRO_EMAIL, AgencyMembership.Role.MEMBER)
        join(INVITED_EMAIL, PRO_EMAIL, AgencyMembership.Role.ADMIN, AgencyMembership.Status.INVITED)
        self.slug = self.pro_org.slug

    def start(self, email, slug=None):
        self._body = {"org_slug": slug or self.slug}
        with mock.patch("apps.growth_agent.views.autopilot.advance_onboarding"):
            return self.signed("POST", "/api/growth/programs/", email)


class WhoCanUseTheAgentTests(AgencyAccessBase):
    def test_the_owner_starts_the_agent(self):
        self.assertEqual(self.start(PRO_EMAIL).status_code, 201)

    def test_an_agency_admin_uses_the_agent_on_the_agencys_brand(self):
        self.assertEqual(self.start(ADMIN_EMAIL).status_code, 201)
        self.assertEqual(self.start(ADMIN_EMAIL).status_code, 200)  # idempotent
        detail = self.signed("GET", f"/api/growth/programs/{self.slug}/", ADMIN_EMAIL)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(GrowthProgram.objects.filter(organization=self.pro_org).count(), 1)

    def test_the_owner_and_the_admin_share_one_program(self):
        self.start(ADMIN_EMAIL)
        self.assertEqual(self.start(PRO_EMAIL).status_code, 200)
        self.assertEqual(
            programs.get_program(PRO_EMAIL, self.slug), programs.get_program(ADMIN_EMAIL, self.slug)
        )

    def test_a_plain_member_cannot_use_the_agent(self):
        self.start(PRO_EMAIL)
        self.assertEqual(self.start(MEMBER_EMAIL).status_code, 404)
        self.assertEqual(
            self.signed("GET", f"/api/growth/programs/{self.slug}/", MEMBER_EMAIL).status_code, 404
        )

    def test_an_invite_not_yet_accepted_gives_no_access(self):
        self.assertEqual(self.start(INVITED_EMAIL).status_code, 404)

    def test_an_admin_of_one_agency_cannot_reach_another_owners_brand(self):
        self.assertEqual(self.start(ADMIN_EMAIL, self.other_org.slug).status_code, 404)
        self.assertIsNone(programs.get_managed_organization(ADMIN_EMAIL, self.other_org.slug))

    def test_a_stranger_gets_the_same_not_found_as_for_a_missing_brand(self):
        outside = self.start(OTHER_EMAIL)
        missing = self.start(OTHER_EMAIL, "no-such-brand")
        self.assertEqual((outside.status_code, missing.status_code), (404, 404))
        self.assertEqual(outside.data, missing.data)

    def test_the_admin_sees_the_agencys_brands_in_their_list(self):
        listed = self.signed("GET", "/api/growth/me/", ADMIN_EMAIL)
        self.assertIn(self.slug, [brand["slug"] for brand in listed.data["brands"]])
        member = self.signed("GET", "/api/growth/me/", MEMBER_EMAIL)
        self.assertEqual(member.data["brands"], [])


class PlanTests(AgencyAccessBase):
    def test_a_teammate_works_on_the_owners_plan_not_their_own(self):
        with mock.patch.dict("os.environ", ENFORCE_LIMITS):
            self.assertTrue(has_growth_access(ADMIN_EMAIL))  # no subscription of their own
            self.assertFalse(has_growth_access(MEMBER_EMAIL))
            self.assertEqual(self.start(ADMIN_EMAIL).status_code, 201)

    def test_an_owner_without_the_plan_gives_their_admins_nothing(self):
        join(ADMIN_EMAIL, OTHER_EMAIL, AgencyMembership.Role.ADMIN)  # OTHER_EMAIL has no subscription
        with mock.patch.dict("os.environ", ENFORCE_LIMITS):
            self.assertIsNone(programs.get_managed_organization(ADMIN_EMAIL, self.other_org.slug))
            self.assertIsNotNone(programs.get_managed_organization(ADMIN_EMAIL, self.slug))


class OwnerOnlyWritesTests(AgencyAccessBase):
    """An admin runs the agent; deciding on drafts and connecting tools stay with the owner."""

    def setUp(self):
        super().setUp()
        self.start(PRO_EMAIL)
        self.base = f"/api/growth/programs/{self.slug}/"

    def test_an_admin_reads_everything_the_owner_reads(self):
        for path in ("approvals/", "plan/", "activity/", "memories/", "chats/", "runs/"):
            self.assertEqual(self.signed("GET", self.base + path, ADMIN_EMAIL).status_code, 200, path)

    def test_an_admin_may_chat_and_keep_notes(self):
        self._body = {"message": "What is waiting?"}
        with mock.patch("apps.growth_agent.views.dispatch_chat_turn"):
            self.assertEqual(self.signed("POST", self.base + "chats/", ADMIN_EMAIL).status_code, 202)
        self._body = {"text": "Write in British English."}
        self.assertEqual(self.signed("POST", self.base + "memories/", ADMIN_EMAIL).status_code, 201)

    def test_an_admin_cannot_decide_on_a_draft_or_connect_a_tool(self):
        self._body = {}
        for path in (
            "actions/abc123/approve/",
            "actions/abc123/reject/",
            "actions/abc123/revoke/",
            "actions/abc123/edit/",
            "actions/abc123/resolve/",
            "connections/gmail/",
            "safety-changes/1/confirm/",
        ):
            response = self.signed("POST", self.base + path, ADMIN_EMAIL)
            self.assertEqual(response.status_code, 403, path)
            self.assertEqual(response.data["detail"], OWNER_ONLY_MESSAGE)

    def test_a_new_endpoint_is_owner_only_until_it_opts_in(self):
        self.assertFalse(GrowthBaseView.admin_writes)

    def test_the_owner_is_never_refused_by_this_rule(self):
        self._body = {}
        response = self.signed("POST", self.base + "actions/abc123/approve/", PRO_EMAIL)
        self.assertNotEqual(response.status_code, 403)

    def test_an_outsider_still_gets_not_found_not_a_hint(self):
        self._body = {}
        for email in (MEMBER_EMAIL, OTHER_EMAIL):
            response = self.signed("POST", self.base + "actions/abc123/approve/", email)
            self.assertEqual(response.status_code, 404, email)

    def test_the_program_says_how_the_caller_reaches_it(self):
        self.assertEqual(self.signed("GET", self.base, PRO_EMAIL).data["access"], "owner")
        self.assertEqual(self.signed("GET", self.base, ADMIN_EMAIL).data["access"], "admin")


@override_settings(PLATFORM_VIEWER_EMAILS=[STAFF_EMAIL])
class StaffViewerTests(AgencyAccessBase):
    """Signalor staff viewing a customer see that customer's agent, and can change nothing."""

    def setUp(self):
        super().setUp()
        self.start(PRO_EMAIL)
        self.base = f"/api/growth/programs/{self.slug}/"

    def view_as(self, method, path, email=STAFF_EMAIL, owner=PRO_EMAIL):
        ts = str(int(time.time()))
        headers = {
            "HTTP_X_GROWTH_EMAIL": email,
            "HTTP_X_GROWTH_TIMESTAMP": ts,
            "HTTP_X_GROWTH_SIGNATURE": sign_request(SECRET, ts, email, method, path),
            "HTTP_X_VIEW_AS_OWNER": owner,
        }
        return getattr(self.client, method.lower())(path, {"message": "hi"}, format="json", **headers)

    def test_staff_read_the_customers_agent(self):
        response = self.view_as("GET", self.base)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["access"], "viewer")
        self.assertEqual(self.view_as("GET", self.base + "approvals/").status_code, 200)

    def test_without_the_header_staff_have_no_access_to_the_brand(self):
        self.assertEqual(self.signed("GET", self.base, STAFF_EMAIL).status_code, 404)

    def test_staff_can_change_nothing_while_viewing(self):
        for method, path in (("POST", "chats/"), ("POST", "memories/"), ("PATCH", "tasks/1/")):
            response = self.view_as(method, self.base + path)
            self.assertEqual(response.status_code, 403, path)
        self.assertEqual(self.view_as("POST", "/api/growth/programs/").status_code, 403)
        self.assertEqual(AgentMessage.objects.count(), 0)

    def test_the_header_is_refused_from_anyone_not_on_the_staff_list(self):
        for email in (OTHER_EMAIL, ADMIN_EMAIL, MEMBER_EMAIL):
            self.assertEqual(self.view_as("GET", self.base, email=email).status_code, 403, email)

    def test_viewing_one_customer_does_not_reach_another(self):
        other = f"/api/growth/programs/{self.other_org.slug}/"
        self.assertEqual(self.view_as("GET", other).status_code, 404)

    def test_each_view_is_logged_with_who_looked_at_whom(self):
        with self.assertLogs("apps", level="INFO") as logs:
            self.view_as("GET", self.base)
        self.assertTrue(any(STAFF_EMAIL in line and PRO_EMAIL in line for line in logs.output))
