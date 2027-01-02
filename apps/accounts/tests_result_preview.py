"""Seven days of full results for an unpaid account, then the normal locks return."""

import importlib
from datetime import timedelta
from unittest import mock

from django.apps import apps as django_apps
from django.test import TestCase
from django.utils import timezone

from apps.accounts import result_access, result_preview
from apps.accounts.models import ResultPreview, Subscription
from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization

EMAIL = "new@brand.in"
SITE = "https://www.brand.in/home"
ENFORCED = {"SUBSCRIPTION_REQUIRED": "true"}


def age(days):
    ResultPreview.objects.update(started_at=timezone.now() - timedelta(days=days))


@mock.patch.dict("os.environ", ENFORCED)
class PreviewTests(TestCase):
    def test_opens_everything_but_the_paid_tools(self):
        result_preview.start(EMAIL.upper(), SITE)
        states = result_access.access_map(EMAIL)
        closed = {s for s, state in states.items() if state != "visible"}
        assert closed == {"agent", "autofix", "content"}

    def test_locks_again_after_seven_days(self):
        result_preview.start(EMAIL, SITE)
        age(6.9)
        assert result_access.state_for(EMAIL, "backlinks") == "visible"
        age(7)
        assert result_access.access_map(EMAIL) == result_access.SECTION_STATES

    def test_a_second_start_does_not_restart_it(self):
        result_preview.start(EMAIL, SITE)
        age(8)
        result_preview.start(EMAIL, "https://other.in")
        assert result_preview.ends_at(EMAIL) is None

    def test_a_new_email_gets_nothing_for_the_same_website(self):
        result_preview.start(EMAIL, SITE)
        result_preview.start("second@brand.in", "brand.in")
        assert result_preview.ends_at("second@brand.in") is None

    def test_it_is_not_a_plan(self):
        result_preview.start(EMAIL, SITE)
        assert result_access.has_full_access(EMAIL) is False
        assert not Subscription.objects.exists()

    def test_nothing_starts_without_an_email_or_a_website(self):
        result_preview.start("", SITE)
        result_preview.start(EMAIL, "")
        assert not ResultPreview.objects.exists()


class ExistingAccountsTests(TestCase):
    def run_for(self, email, url, **extra):
        org = Organization.objects.create(name="B", url=url, owner_email=email)
        return AnalysisRun.objects.create(url=url, email=email, organization=org, **extra)

    def backfill(self):
        migration = importlib.import_module("apps.accounts.migrations.0032_result_preview")
        migration.start_for_existing_accounts(django_apps, None)

    def test_only_unpaid_accounts_with_an_analysis_start_today(self):
        self.run_for(EMAIL, SITE, status="complete")
        self.run_for("copy@brand.in", "https://brand.in", status="complete")
        self.run_for("failed@x.in", "https://x.in", status="failed")
        self.run_for("paid@y.in", "https://y.in", status="complete")
        self.run_for("ended@z.in", "https://z.in", status="complete")
        Subscription.objects.create(email="paid@y.in", plan="basic", status="active")
        Subscription.objects.create(email="ended@z.in", plan="basic", status="canceled")
        self.backfill()
        assert set(ResultPreview.objects.values_list("email", flat=True)) == {EMAIL, "ended@z.in"}
        assert result_preview.ends_at(EMAIL) > timezone.now() + timedelta(days=6.9)
