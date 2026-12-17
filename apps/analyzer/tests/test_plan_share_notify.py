"""Sharing a Plan deliverable tells the client: by email when the agency gives an address,
and in the brand's Slack channel when one is connected."""

from unittest import mock

from django.core import mail
from django.test import TestCase
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, PlanDeliverable
from apps.analyzer.services import plan_share_notify as notify
from apps.organizations.models import Organization

OWNER = "owner@acme.com"
SLACK = "apps.analyzer.services.plan_share_notify.slack_notify.notify_deliverable_shared"


class ShareNotifyTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.com", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://acme.com", email=OWNER, organization=self.org, status=AnalysisRun.Status.COMPLETE
        )
        self.deliverable = PlanDeliverable.objects.create(
            organization=self.org,
            title="TECH-03 · /llms.txt Creation",
            pillar="technical",
            owner="agency",
            client_responsibility="Add it to the site's pages",
        )
        self.client = APIClient()

    def share(self, **body):
        url = f"/api/analyzer/runs/s/{self.run.slug}/plan/deliverables/{self.deliverable.pk}/share/"
        return self.client.post(url, body, format="json")

    def test_an_email_goes_to_the_address_the_agency_gave(self):
        with mock.patch(SLACK, return_value=False):
            res = self.share(client_email="client@acme.com")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["client@acme.com"])
        self.assertIn("TECH-03", message.subject)
        self.assertIn("Add it to the site's pages", message.body)
        self.assertIn("/dashboard/", message.body)

    def test_no_email_without_an_address(self):
        with mock.patch(SLACK, return_value=False):
            self.share()
        self.assertEqual(mail.outbox, [])

    def test_a_bad_address_is_refused_before_anything_is_shared(self):
        with mock.patch(SLACK, return_value=False) as slack:
            res = self.share(client_email="not-an-email")
        self.assertEqual(res.status_code, 400)
        self.deliverable.refresh_from_db()
        self.assertIsNone(self.deliverable.shared_at)
        slack.assert_not_called()

    def test_slack_is_told_once_on_the_first_share_only(self):
        with mock.patch(SLACK, return_value=True) as slack:
            self.share()
            self.share()
        self.assertEqual(slack.call_count, 1)
        self.assertEqual(slack.call_args.args[0], self.org.pk)

    def test_email_is_not_resent_when_the_share_is_repeated(self):
        with mock.patch(SLACK, return_value=False):
            self.share(client_email="client@acme.com")
            self.share(client_email="client@acme.com")
        self.assertEqual(len(mail.outbox), 1)

    def test_a_mail_failure_does_not_undo_the_share(self):
        with (
            mock.patch(SLACK, return_value=False),
            mock.patch.object(notify, "send_mail", side_effect=OSError("smtp down")),
        ):
            res = self.share(client_email="client@acme.com")
        self.assertEqual(res.status_code, 200)
        self.deliverable.refresh_from_db()
        self.assertIsNotNone(self.deliverable.shared_at)
