"""GET /actions/?org_id= keeps the active brand's tasks (the sidebar badge counted every brand's)."""

from django.test import TestCase

from apps.analyzer.models import AnalysisRun, UserAction
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

ME, OTHER = "me@corp.com", "other@corp.com"


def _task(email: str, org: Organization, title: str) -> UserAction:
    run = AnalysisRun.objects.create(url=org.url, email=email, organization=org, status="complete")
    return UserAction.objects.create(
        user_email=email, analysis_run=run, action_type="add_faq", title=title,
        status=UserAction.ActionStatus.PENDING,
    )  # fmt: skip


class ActionsBrandFilterTests(TestCase):
    def setUp(self):
        self.a = Organization.objects.create(name="A", url="https://a.com", owner_email=ME)
        self.b = Organization.objects.create(name="B", url="https://b.com", owner_email=ME)
        self.theirs = Organization.objects.create(name="T", url="https://t.com", owner_email=OTHER)
        _task(ME, self.a, "A task")
        _task(ME, self.b, "B task")
        _task(OTHER, self.theirs, "Their task")

    def titles(self, query=""):
        with signed_in(ME):
            return sorted(t["title"] for t in self.client.get(f"/api/analyzer/actions/{query}").json())

    def test_without_a_brand_every_own_task_is_listed(self):
        self.assertEqual(self.titles(), ["A task", "B task"])

    def test_org_id_keeps_that_brands_tasks(self):
        self.assertEqual(self.titles(f"?org_id={self.b.pk}"), ["B task"])

    def test_org_id_never_widens_to_another_accounts_brand(self):
        self.assertEqual(self.titles(f"?org_id={self.theirs.pk}"), [])

    def test_a_malformed_org_id_is_ignored(self):
        self.assertEqual(self.titles("?org_id=abc"), ["A task", "B task"])
