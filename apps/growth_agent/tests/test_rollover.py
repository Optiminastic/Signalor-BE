"""
Month rollover: a finished plan closes and the next month's plan starts by itself,
without repeating done work or planning tasks no channel can run.

Run: python manage.py test apps.growth_agent.tests.test_rollover --settings=config.settings.test
"""

from datetime import timedelta
from unittest import mock

from django.utils import timezone

from apps.analyzer.models import AnalysisRun

from ..models import AgentActionLog, GrowthCycle, GrowthProgram, GrowthTask, PositioningReport, WeeklySnapshot
from ..services.planning import plan, rollover
from ..services.scheduling import tick
from ..services.tracking import tracker
from .test_api import PRO_EMAIL, GrowthApiTestCase
from .test_planning import _report

DISPATCH_REPORT = "apps.growth_agent.analysis_tasks.dispatch_positioning_report"
DISPATCH_SNAPSHOT = "apps.growth_agent.analysis_tasks.dispatch_weekly_snapshot"
CYCLE_DAYS = 28


class RolloverTestCase(GrowthApiTestCase):
    def setUp(self):
        super().setUp()
        self.today = timezone.now().date()
        self.program = GrowthProgram.objects.create(
            organization=self.pro_org, created_by_email=PRO_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.run = self.analysis()
        self.report = self.complete_report(self.run)

    def analysis(self) -> AnalysisRun:
        return AnalysisRun.objects.create(
            organization=self.pro_org,
            url=self.pro_org.url,
            brand_name="Pro Brand",
            email=PRO_EMAIL,
            status=AnalysisRun.Status.COMPLETE,
        )

    def complete_report(self, run, **overrides) -> PositioningReport:
        return PositioningReport.objects.create(
            program=self.program,
            analysis_run=run,
            status=PositioningReport.Status.COMPLETE,
            **_report(**overrides),
        )

    def past_cycle(self, *, ended_days_ago: int) -> GrowthCycle:
        ends = self.today - timedelta(days=ended_days_ago)
        return GrowthCycle.objects.create(
            program=self.program,
            positioning_report=self.report,
            starts_on=ends - timedelta(days=CYCLE_DAYS - 1),
            ends_on=ends,
        )

    def final_snapshot(self, cycle, status) -> WeeklySnapshot:
        return WeeklySnapshot.objects.create(
            cycle=cycle, week=4, kind=WeeklySnapshot.Kind.SCHEDULED, status=status
        )


class CloseFinishedCycleTests(RolloverTestCase):
    def test_a_plan_still_running_stays_open(self):
        cycle = self.past_cycle(ended_days_ago=-3)  # ends in three days
        self.assertFalse(rollover.close_finished_cycle(self.program, self.today))
        cycle.refresh_from_db()
        self.assertEqual(cycle.status, GrowthCycle.Status.ACTIVE)

    def test_a_finished_plan_waits_for_its_final_check(self):
        cycle = self.past_cycle(ended_days_ago=1)
        self.final_snapshot(cycle, WeeklySnapshot.Status.PENDING)
        self.assertFalse(rollover.close_finished_cycle(self.program, self.today))

    def test_a_failed_final_check_still_closes_the_plan(self):
        cycle = self.past_cycle(ended_days_ago=1)
        self.final_snapshot(cycle, WeeklySnapshot.Status.FAILED)
        self.assertTrue(rollover.close_finished_cycle(self.program, self.today))
        cycle.refresh_from_db()
        self.assertEqual(cycle.status, GrowthCycle.Status.COMPLETED)

    def test_a_final_check_that_never_lands_closes_after_the_grace_period(self):
        self.past_cycle(ended_days_ago=rollover.FINAL_SNAPSHOT_GRACE.days + 1)
        self.assertTrue(rollover.close_finished_cycle(self.program, self.today))


class StartNextCycleTests(RolloverTestCase):
    def test_an_active_brand_without_a_plan_gets_the_next_month(self):
        cycle = rollover.start_next_cycle(self.program)
        self.assertIsNotNone(cycle)
        self.assertTrue(cycle.tasks.exists())
        self.assertEqual(plan.active_cycle(self.program), cycle)
        entry = AgentActionLog.objects.get(action=rollover.MONTH_PLAN_CREATED)
        self.assertEqual(entry.detail["tasks"], cycle.tasks.count())

    def test_a_brand_with_an_open_plan_is_left_alone(self):
        self.past_cycle(ended_days_ago=-10)
        self.assertIsNone(rollover.start_next_cycle(self.program))
        self.assertEqual(GrowthCycle.objects.count(), 1)

    def test_paused_brands_get_no_new_plan(self):
        GrowthProgram.objects.filter(pk=self.program.pk).update(status=GrowthProgram.Status.PAUSED)
        self.program.refresh_from_db()
        self.assertIsNone(rollover.start_next_cycle(self.program))

    def test_done_work_is_not_planned_again(self):
        old = self.past_cycle(ended_days_ago=5)
        old.status = GrowthCycle.Status.COMPLETED
        old.save()
        GrowthTask.objects.create(
            cycle=old,
            week=1,
            scheduled_for=old.starts_on,
            channel="outreach_email",
            tactic="listicle_inclusion",
            title="Get listed",
            target="Best-Tools.com",
            status=GrowthTask.Status.DONE,
        )
        cycle = rollover.start_next_cycle(self.program)
        keys = set(cycle.tasks.values_list("tactic", "target"))
        self.assertNotIn(("listicle_inclusion", "best-tools.com"), keys)
        self.assertIn(("publisher_pitch", "news.com"), keys)

    def test_nothing_new_means_no_empty_plan(self):
        old = self.past_cycle(ended_days_ago=5)
        old.status = GrowthCycle.Status.COMPLETED
        old.save()
        empty = {"citation_gaps": [], "lost_prompts": [], "entity_gaps": [], "context_gaps": {}}
        self.complete_report(self.analysis(), **empty)
        self.assertIsNone(rollover.start_next_cycle(self.program))
        self.assertIsNone(plan.active_cycle(self.program))

    def test_tasks_no_channel_can_run_are_never_planned(self):
        cycle = rollover.start_next_cycle(self.program)
        self.assertFalse(cycle.tasks.filter(channel="entity").exists())


class FreshReportTests(RolloverTestCase):
    def test_a_new_analysis_gets_its_report_before_the_plan(self):
        self.analysis()
        with mock.patch(DISPATCH_REPORT) as dispatch:
            self.assertIsNone(rollover.start_next_cycle(self.program))
        dispatch.assert_called_once()
        self.assertIsNone(plan.active_cycle(self.program))

    def test_a_report_being_built_holds_the_plan(self):
        PositioningReport.objects.create(program=self.program, analysis_run=self.analysis())
        with mock.patch(DISPATCH_REPORT) as dispatch:
            self.assertIsNone(rollover.start_next_cycle(self.program))
        dispatch.assert_not_called()

    def test_a_failed_report_is_not_retried_and_the_last_good_one_is_used(self):
        PositioningReport.objects.create(
            program=self.program, analysis_run=self.analysis(), status=PositioningReport.Status.FAILED
        )
        with mock.patch(DISPATCH_REPORT) as dispatch:
            cycle = rollover.start_next_cycle(self.program)
        dispatch.assert_not_called()
        self.assertEqual(cycle.positioning_report, self.report)


class TickTrackingTests(RolloverTestCase):
    def test_the_tick_takes_the_weekly_snapshot_when_it_is_due(self):
        cycle = self.past_cycle(ended_days_ago=-20)  # eight days in: week 1 is over
        with mock.patch(DISPATCH_SNAPSHOT) as dispatch:
            snapshot = tracker.start_due_snapshot(self.program, self.today)
            again = tracker.start_due_snapshot(self.program, self.today)
        self.assertEqual((snapshot.cycle, snapshot.week), (cycle, 1))
        self.assertIsNone(again)  # one snapshot per week, never a second while pending
        dispatch.assert_called_once_with(snapshot.id)

    def test_tracking_and_rollover_run_first_in_the_tick(self):
        names = [name for name, _ in tick._periodic_steps(self.program)]
        self.assertEqual(names[:2], ["tracking", "plan_rollover"])
