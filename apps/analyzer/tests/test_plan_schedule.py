"""A brand is analysed as often, and with as many prompts, as its owner's plan sells."""

import os
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import Subscription
from apps.analyzer import plan_schedule
from apps.analyzer.enrollment import enroll_organization
from apps.analyzer.models import AnalysisRun, PromptTrack, ScheduledAnalysis
from apps.analyzer.scheduled_runs import execute_scheduled_analysis, next_run_after
from apps.analyzer.site_audit import runner
from apps.analyzer.site_audit.client import run_deadline_sec
from apps.organizations.models import Organization

OWNER = "maya@northwind.com"
PAYWALL = {"SUBSCRIPTION_REQUIRED": "true"}
Frequency = ScheduledAnalysis.Frequency


def on_plan(plan: str, status: str = "active") -> None:
    Subscription.objects.update_or_create(email=OWNER, defaults={"plan": plan, "status": status})


def brand() -> Organization:
    return Organization.objects.create(name="Northwind", url="https://northwind.com", owner_email=OWNER)


@mock.patch.dict(os.environ, PAYWALL)
class WhatThePlanSellsTests(TestCase):
    def test_each_plan_has_its_cadence_and_prompts_from_the_pricing_sheet(self):
        sold = {
            "basic": (Frequency.BIWEEKLY, 10),
            "plus": (Frequency.WEEKLY, 20),
            "max": (Frequency.DAILY, 50),
            "brand_max": (Frequency.DAILY, 50),
            "agency_basic": (Frequency.BIWEEKLY, 10),
            "agency_plus": (Frequency.WEEKLY, 20),
        }
        for plan, expected in sold.items():
            on_plan(plan)
            self.assertEqual(
                (plan_schedule.frequency_for(OWNER), plan_schedule.prompts_for(OWNER)), expected, plan
            )

    def test_an_account_without_a_plan_gets_the_free_analysis_size(self):
        self.assertEqual(plan_schedule.prompts_for(OWNER), plan_schedule.DEFAULT_PROMPTS)
        self.assertFalse(plan_schedule.may_run_on_schedule(OWNER))

    def test_each_plan_reads_the_pages_it_sells(self):
        self.assertEqual(plan_schedule.pages_for(OWNER), 1)
        sold = {"basic": 5, "plus": 25, "max": 100, "brand_max": 1000, "agency_plus": 25, "starter": 100}
        for plan, pages in sold.items():
            on_plan(plan)
            self.assertEqual(plan_schedule.pages_for(OWNER), pages, plan)

    def test_a_plan_that_has_ended_counts_as_no_plan(self):
        on_plan("max", status="canceled")
        self.assertEqual(plan_schedule.prompts_for(OWNER), plan_schedule.DEFAULT_PROMPTS)
        self.assertFalse(plan_schedule.may_run_on_schedule(OWNER))

    def test_older_plans_and_internal_accounts_keep_weekly_and_six_prompts(self):
        on_plan("starter")
        self.assertEqual(
            (plan_schedule.frequency_for(OWNER), plan_schedule.prompts_for(OWNER)), (Frequency.WEEKLY, 6)
        )
        internal = "dev@optiminastic.com"
        self.assertEqual(
            (plan_schedule.frequency_for(internal), plan_schedule.prompts_for(internal)),
            (Frequency.WEEKLY, 6),
        )

    def test_every_frequency_has_an_interval(self):
        for frequency in Frequency.values:
            if frequency != Frequency.ONCE:
                self.assertIn(frequency, plan_schedule.FREQUENCY_INTERVAL)
        start = timezone.now()
        self.assertEqual(next_run_after(start, Frequency.DAILY, start) - start, timedelta(days=1))
        self.assertEqual(next_run_after(start, Frequency.BIWEEKLY, start) - start, timedelta(days=14))


@mock.patch.dict(os.environ, PAYWALL)
class SchedulesFollowThePlanTests(TestCase):
    def test_a_new_brand_is_scheduled_at_its_owners_cadence(self):
        on_plan("max")
        schedule = ScheduledAnalysis.objects.get(organization=brand())
        self.assertEqual(schedule.frequency, Frequency.DAILY)
        self.assertLess(schedule.next_run_at, timezone.now() + timedelta(days=2, hours=1))

    def test_buying_a_faster_plan_pulls_the_next_analysis_in(self):
        org = brand()  # no plan yet: weekly, about a week out
        on_plan("max")
        self.assertEqual(plan_schedule.sync_owner_schedules(OWNER), 1)
        schedule = ScheduledAnalysis.objects.get(organization=org)
        self.assertEqual(schedule.frequency, Frequency.DAILY)
        self.assertLessEqual(schedule.next_run_at, timezone.now() + timedelta(days=1, minutes=1))

    def test_moving_to_a_slower_plan_keeps_the_next_run_and_slows_down_after(self):
        org = brand()
        before = ScheduledAnalysis.objects.get(organization=org).next_run_at
        on_plan("basic")
        plan_schedule.sync_owner_schedules(OWNER)
        schedule = ScheduledAnalysis.objects.get(organization=org)
        self.assertEqual((schedule.frequency, schedule.next_run_at), (Frequency.BIWEEKLY, before))

    def test_syncing_twice_changes_nothing_the_second_time(self):
        brand()
        on_plan("max")
        plan_schedule.sync_owner_schedules(OWNER)
        self.assertEqual(plan_schedule.sync_owner_schedules(OWNER), 0)

    def test_another_owners_brands_are_not_touched(self):
        other = Organization.objects.create(name="Else", url="https://else.com", owner_email="sam@else.com")
        brand()
        on_plan("max")
        plan_schedule.sync_owner_schedules(OWNER)
        self.assertEqual(ScheduledAnalysis.objects.get(organization=other).frequency, Frequency.WEEKLY)

    def test_enrolling_again_leaves_an_existing_schedule_alone(self):
        org = brand()
        on_plan("max")
        self.assertEqual(enroll_organization(org).frequency, Frequency.WEEKLY)


@mock.patch.dict(os.environ, PAYWALL)
class ScheduledRunsNeedAPlanTests(TestCase):
    def due_schedule(self) -> ScheduledAnalysis:
        schedule = ScheduledAnalysis.objects.get(organization=brand())
        ScheduledAnalysis.objects.filter(pk=schedule.pk).update(
            next_run_at=timezone.now() - timedelta(minutes=5)
        )
        return schedule

    @mock.patch("apps.analyzer.tasks.run_single_page_analysis")
    @mock.patch("apps.analyzer.tasks._kickoff_sitemap_audit")
    def test_an_account_without_a_plan_is_not_analysed_on_a_schedule(self, _audit, analyze):
        schedule = self.due_schedule()
        self.assertFalse(execute_scheduled_analysis(schedule.id))
        analyze.assert_not_called()
        self.assertFalse(AnalysisRun.objects.exists())
        schedule.refresh_from_db()
        self.assertGreater(schedule.next_run_at, timezone.now())  # looked at again next cycle, not every tick

    @mock.patch("apps.analyzer.tasks.run_single_page_analysis")
    @mock.patch("apps.analyzer.tasks._kickoff_sitemap_audit")
    def test_a_paying_account_is(self, _audit, analyze):
        schedule = self.due_schedule()
        on_plan("plus")
        self.assertTrue(execute_scheduled_analysis(schedule.id))
        analyze.assert_called_once()

    @mock.patch("apps.analyzer.tasks.run_single_page_analysis")
    @mock.patch("apps.analyzer.tasks._kickoff_sitemap_audit")
    def test_a_scheduled_run_asks_the_prompts_the_brand_tracks(self, _audit, _analyze):
        schedule = self.due_schedule()
        on_plan("plus")
        earlier = AnalysisRun.objects.create(
            organization=schedule.organization, url=schedule.url, email=OWNER, status="complete"
        )
        for i in range(15):
            PromptTrack.objects.create(analysis_run=earlier, prompt_text=f"my prompt {i}")
        execute_scheduled_analysis(schedule.id)
        run = AnalysisRun.objects.exclude(pk=earlier.pk).get()
        self.assertEqual(run.onboarding_prompts, [f"my prompt {i}" for i in range(15)])


@mock.patch.dict(os.environ, PAYWALL)
class PromptsAskedTests(TestCase):
    def asked(self) -> dict:
        org = brand()
        run = AnalysisRun.objects.create(organization=org, url=org.url, email=OWNER)
        client = mock.Mock()
        client.start.side_effect = runner.SiteAuditError("stop here")
        with mock.patch.object(runner.SiteAuditClient, "from_settings", return_value=client):
            runner.run_site_audit_analysis(run.id)
        return client.start.call_args.kwargs

    def prompts_asked(self) -> int:
        return self.asked()["prompts"]

    def test_the_analysis_reads_the_pages_the_plan_sells(self):
        on_plan("basic")
        self.assertEqual(self.asked()["max_pages"], 5)

    def test_a_large_crawl_gets_longer_to_finish(self):
        self.assertEqual(run_deadline_sec(5), 600)
        self.assertEqual(run_deadline_sec(1000), 1050)

    def test_the_analysis_asks_the_number_of_prompts_the_plan_sells(self):
        on_plan("max")
        self.assertEqual(self.prompts_asked(), 50)

    def test_the_free_analysis_asks_six(self):
        self.assertEqual(self.prompts_asked(), 6)
