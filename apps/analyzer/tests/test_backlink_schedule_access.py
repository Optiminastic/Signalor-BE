"""The Auto Backlinks endpoints resolve their run through the scoping seam.

Before, holding a run slug was enough to switch a brand's daily auto-publishing
on or off. A verified caller who is not on the brand now gets 404 and changes nothing.
"""

from unittest.mock import patch

from django.test import TestCase

from apps.analyzer.models import AnalysisRun, BacklinkSchedule
from apps.organizations.models import Organization


class ScheduleAccessTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", owner_email="o@acme.com")
        self.run = AnalysisRun.objects.create(url="https://acme.com", organization=self.org)

    def _as(self, email):
        from core.auth.jwt import VerifiedUser

        return patch(
            "rest_framework.request.Request.user",
            new_callable=lambda: property(lambda _self: VerifiedUser(email=email)),
        )

    def _url(self, path):
        return f"/api/analyzer/runs/s/{self.run.slug}/backlinks/{path}"

    def test_a_verified_stranger_cannot_switch_the_schedule(self):
        with self._as("stranger@example.com"):
            resp = self.client.post(
                self._url("schedule/"), {"is_active": False}, content_type="application/json"
            )
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(BacklinkSchedule.objects.exists())

    def test_a_verified_stranger_cannot_read_the_schedule_or_posts(self):
        with self._as("stranger@example.com"):
            self.assertEqual(self.client.get(self._url("schedule/")).status_code, 404)
            self.assertEqual(self.client.get(self._url("our/")).status_code, 404)

    def test_the_owner_can_read_the_schedule(self):
        with self._as("o@acme.com"):
            resp = self.client.get(self._url("schedule/"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("is_active", resp.json())
