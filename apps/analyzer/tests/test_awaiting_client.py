"""An action can wait for the client: still open, counted on its own, never raised twice."""

from django.test import TestCase
from django.urls import reverse

from apps.analyzer.agent_plan import done_action_count, ranked_open_actions
from apps.analyzer.models import AnalysisRun, UserAction
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

ME, OTHER = "me@corp.com", "other@corp.com"
AWAITING = UserAction.ActionStatus.AWAITING_CLIENT


class AwaitingClientTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="A", url="https://a.com", owner_email=ME)
        self.run = AnalysisRun.objects.create(
            url="https://a.com", email=ME, organization=self.org, status="complete"
        )
        self.action = UserAction.objects.create(
            user_email=ME, analysis_run=self.run, action_type="add_faq", title="Add questions"
        )

    def set_status(self, email=ME, status=AWAITING):
        url = reverse("analyzer:action-update", kwargs={"action_id": self.action.pk})
        with signed_in(email):
            response = self.client.post(url, {"status": status}, content_type="application/json")
        self.action.refresh_from_db()
        return response.status_code

    def test_it_can_be_set_and_keeps_the_first_start_time(self):
        self.assertEqual(self.set_status(), 200)
        self.assertEqual(self.action.status, AWAITING)
        started = self.action.started_at
        self.assertIsNotNone(started)
        self.set_status(status=UserAction.ActionStatus.IN_PROGRESS)
        self.assertEqual(self.action.started_at, started)

    def test_it_is_still_open(self):
        self.set_status()
        self.assertEqual([a.pk for a in ranked_open_actions(self.run)], [self.action.pk])
        self.assertEqual(done_action_count(self.run), 0)

    def test_the_totals_count_it(self):
        self.set_status()
        with signed_in(ME):
            stats = self.client.get(reverse("analyzer:action-stats")).json()
        self.assertEqual((stats["awaiting_client_actions"], stats["pending_actions"]), (1, 0))

    def test_another_account_cannot_change_it(self):
        self.assertEqual(self.set_status(email=OTHER), 404)
        self.assertEqual(self.action.status, UserAction.ActionStatus.PENDING)
