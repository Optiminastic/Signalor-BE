"""The Free plan: an unpaid account runs one analysis, on one page, and nothing more."""

import os
from unittest import mock

from django.test import TestCase

from apps.accounts.models import AccountProfile, Subscription
from apps.accounts.subscription_utils import analysis_allowed_for_email
from apps.analyzer import free_analysis
from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization

EMAIL = "new.user@example.com"
SITE = "https://acme.com"
ENFORCED = {"SUBSCRIPTION_REQUIRED": "true"}


@mock.patch.dict(os.environ, ENFORCED)
class FreeAnalysisBlockTests(TestCase):
    def make_run(self, status="complete", email=EMAIL, url=SITE):
        org = Organization.objects.create(name="Acme", url=url, owner_email=email)
        return AnalysisRun.objects.create(url=url, email=email, organization=org, status=status)

    def test_a_new_account_may_run_its_first_analysis(self):
        assert free_analysis.free_analysis_block(EMAIL, SITE) is None

    def test_the_second_analysis_needs_a_plan(self):
        self.make_run()
        message = free_analysis.free_analysis_block(EMAIL, "https://other.com")
        assert message == free_analysis.FREE_USED_MESSAGE

    def test_a_failed_analysis_does_not_use_up_the_free_one(self):
        self.make_run(status="failed")
        assert free_analysis.free_analysis_block(EMAIL, SITE) is None

    def test_another_accounts_analysis_is_not_counted(self):
        self.make_run(email="someone.else@example.com", url="https://else.com")
        assert free_analysis.free_analysis_block(EMAIL, SITE) is None

    def test_an_agency_account_needs_a_plan(self):
        AccountProfile.objects.create(email=EMAIL, account_type="agency")
        assert free_analysis.free_analysis_block(EMAIL, SITE) == free_analysis.AGENCY_MESSAGE

    def test_no_email_needs_a_plan(self):
        assert free_analysis.free_analysis_block("", SITE) == free_analysis.FREE_USED_MESSAGE


class NoMoreNinetyDayTrialTests(TestCase):
    @mock.patch.dict(os.environ, ENFORCED)
    def test_a_new_account_is_not_given_a_subscription_row(self):
        allowed, _ = analysis_allowed_for_email(EMAIL, SITE)
        assert allowed is False
        assert not Subscription.objects.filter(email=EMAIL).exists()


@mock.patch.dict(os.environ, ENFORCED)
class CrawlBudgetTests(TestCase):
    def run_for(self, email):
        org = Organization.objects.create(name="Acme", url=SITE, owner_email=email)
        return AnalysisRun.objects.create(url=SITE, email=email, organization=org)

    def test_an_unpaid_account_crawls_only_the_homepage(self):
        assert free_analysis.extra_pages_to_crawl(self.run_for(EMAIL)) == 0

    def test_a_paid_account_crawls_the_full_budget(self):
        Subscription.objects.create(email=EMAIL, plan="starter", status="active")
        assert free_analysis.extra_pages_to_crawl(self.run_for(EMAIL)) == free_analysis.PAID_EXTRA_PAGES

    def test_an_internal_account_crawls_the_full_budget(self):
        run = self.run_for("dev@optiminastic.com")
        assert free_analysis.extra_pages_to_crawl(run) == free_analysis.PAID_EXTRA_PAGES

    def test_everyone_crawls_the_full_budget_when_payment_is_not_enforced(self):
        with mock.patch.dict(os.environ, {"SUBSCRIPTION_REQUIRED": "false"}):
            assert free_analysis.extra_pages_to_crawl(self.run_for(EMAIL)) == free_analysis.PAID_EXTRA_PAGES
