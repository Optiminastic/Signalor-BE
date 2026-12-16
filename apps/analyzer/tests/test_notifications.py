"""The top-bar notification feed: what it shows and who sees it.

Run: python manage.py test apps.analyzer.tests.test_notifications
"""

from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, UserAction
from apps.analyzer.services.notifications import feed
from apps.organizations.models import Organization

OWNER = "owner@acme.com"
OTHER = "other@evil.com"


def _as(email):
    from core.auth.jwt import VerifiedUser

    return mock.patch(
        "rest_framework.request.Request.user",
        new_callable=lambda: property(lambda _self: VerifiedUser(email=email)),
    )


class FeedTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", owner_email=OWNER)
        self.done = AnalysisRun.objects.create(
            organization=self.org,
            url="https://acme.com",
            email=OWNER,
            brand_name="Acme",
            status=AnalysisRun.Status.COMPLETE,
        )
        self.failed = AnalysisRun.objects.create(
            organization=self.org, url="https://acme.com", email=OWNER, status=AnalysisRun.Status.FAILED
        )
        AnalysisRun.objects.create(
            organization=self.org, url="https://acme.com", email=OWNER
        )  # still running

    def test_finished_and_failed_analyses_of_own_brands(self):
        kinds = sorted(i["kind"] for i in feed(OWNER))
        self.assertEqual(kinds, ["analysis_complete", "analysis_failed"])
        item = next(i for i in feed(OWNER) if i["kind"] == "analysis_complete")
        self.assertEqual(item["title"], "Analysis finished for Acme")
        self.assertEqual(item["path"], f"/dashboard/{self.org.slug}")

    def test_another_account_sees_nothing_of_this_brand(self):
        self.assertEqual(feed(OTHER), [])

    def test_old_analyses_drop_off(self):
        AnalysisRun.objects.filter(pk__in=[self.done.pk, self.failed.pk]).update(
            updated_at=timezone.now() - timedelta(days=40)
        )
        self.assertEqual(feed(OWNER), [])

    def test_tasks_assigned_by_someone_else(self):
        UserAction.objects.create(
            user_email=OWNER,
            assignee_email="mate@acme.com",
            analysis_run=self.done,
            action_type=UserAction.ActionType.choices[0][0],
            title="Fix robots.txt",
        )
        UserAction.objects.create(
            user_email="mate@acme.com",
            assignee_email="mate@acme.com",
            analysis_run=self.done,
            action_type=UserAction.ActionType.choices[0][0],
            title="My own task",
        )
        tasks = [i for i in feed("mate@acme.com") if i["kind"] == "task_assigned"]
        self.assertEqual([t["detail"] for t in tasks], ["Fix robots.txt"])
        self.assertTrue(tasks[0]["path"].endswith(f"/tasks/{tasks[0]['id'].split('-')[1]}"))


class EndpointTests(TestCase):
    def test_returns_the_callers_feed(self):
        org = Organization.objects.create(name="Acme", owner_email=OWNER)
        AnalysisRun.objects.create(
            organization=org, url="https://acme.com", email=OWNER, status=AnalysisRun.Status.COMPLETE
        )
        with _as(OWNER):
            mine = APIClient().get("/api/analyzer/notifications/")
        with _as(OTHER):
            theirs = APIClient().get("/api/analyzer/notifications/")
        self.assertEqual(mine.status_code, 200)
        self.assertEqual(len(mine.data["items"]), 1)
        self.assertEqual(theirs.data["items"], [])
