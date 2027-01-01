"""The health check names the running version: the deploy waits for it."""

from django.test import TestCase, override_settings
from django.urls import reverse


class HealthVersionTests(TestCase):
    @override_settings(APP_VERSION="abc123")
    def test_it_reports_the_commit_it_was_built_from(self):
        res = self.client.get(reverse("health-check"))
        self.assertEqual((res.status_code, res.json()["version"]), (200, "abc123"))
