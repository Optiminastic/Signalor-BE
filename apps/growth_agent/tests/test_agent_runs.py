"""
Agent runs: the add-to-calendar tool, scheduling, the runner, recovery and the API.

The model is always scripted (no network). Dates are built around today, because
the planning tool checks tasks against the real current day.

Run: python manage.py test apps.growth_agent.tests.test_agent_runs --settings=config.settings.test
"""

from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from ..models import AgentActionLog, GrowthCycle, GrowthProgram, GrowthTask
from ..models_runs import AgentRoutine, AgentRun, AgentRunStep
from ..services.agent import plan_tools, policy
from ..services.agent.loop import FINISH_TOOL
from ..services.agent.model import ModelTurn, ScriptedModel, scripted_call, scripted_turn
from ..services.agent.results import Failure
from ..services.runs import recovery, routines, runner, scheduler
from .test_api import OTHER_EMAIL, PRO_EMAIL, GrowthApiTestCase

DISPATCH = "apps.growth_agent.services.runs.scheduler.dispatch_run"
SATURDAY = 5


def next_weekday(day):
    while day.weekday() >= SATURDAY:
        day += timedelta(days=1)
    return day


class RunsTestCase(GrowthApiTestCase):
    def setUp(self):
        super().setUp()
        self.today = timezone.now().date()
        self.program = GrowthProgram.objects.create(
            organization=self.pro_org, created_by_email=PRO_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        start = self.today - timedelta(days=self.today.weekday())  # this week's Monday
        self.cycle = GrowthCycle.objects.create(
            program=self.program, starts_on=start, ends_on=start + timedelta(days=27)
        )
        self.day = next_weekday(self.today + timedelta(days=1))

    def task_args(self, **overrides):
        args = {
            "tactic": "comparison_page",
            "title": "Comparison page: Pro Brand vs Acme",
            "target": "best geo tool",
            "scheduled_for": self.day.isoformat(),
            "rationale": "Acme wins 'best geo tool' on ChatGPT and Perplexity.",
        }
        return {**args, **overrides}


class AddCalendarTaskTests(RunsTestCase):
    def add(self, **overrides):
        return plan_tools.add_calendar_task(self.program, self.task_args(**overrides), today=self.today)

    def test_adds_a_task_on_the_right_week_with_its_evidence(self):
        result = self.add()
        self.assertTrue(result.ok)
        task = GrowthTask.objects.get(pk=result.changed[0])
        self.assertEqual((task.channel, task.scheduled_for), ("owned_content", self.day))
        self.assertEqual(task.week, (self.day - self.cycle.starts_on).days // 7 + 1)
        self.assertIn("Acme", task.rationale)
        self.assertTrue(AgentActionLog.objects.filter(action=plan_tools.TASK_ADDED, task=task).exists())

    def test_the_model_cannot_pick_the_channel(self):
        result = self.add(tactic="listicle_inclusion", channel="owned_social")
        self.assertEqual(GrowthTask.objects.get(pk=result.changed[0]).channel, "outreach_email")

    def test_invalid_input_is_refused_with_a_hint(self):
        cases = {
            "tactic": self.add(tactic="reddit_spam"),
            "outside": self.add(scheduled_for=(self.cycle.ends_on + timedelta(days=3)).isoformat()),
            "bad date": self.add(scheduled_for="next tuesday"),
            "no evidence": self.add(rationale=" "),
            "http": self.add(target_url="http://example.com"),
        }
        for name, result in cases.items():
            self.assertEqual(result.failure, Failure.INVALID, name)
        self.assertIn("comparison_page", cases["tactic"].hint)
        self.assertFalse(GrowthTask.objects.exists())

    def test_weekends_and_the_past_are_refused(self):
        saturday = self.cycle.starts_on + timedelta(days=5)
        self.assertIn("weekdays", self.add(scheduled_for=saturday.isoformat()).message)
        if self.cycle.starts_on < self.today:
            self.assertIn("past", self.add(scheduled_for=self.cycle.starts_on.isoformat()).message)

    def test_duplicates_of_planned_or_done_work_are_refused(self):
        self.assertTrue(self.add().ok)
        again = self.add(target="BEST GEO TOOL", title="Another")
        self.assertEqual(again.failure, Failure.LIMIT)

    def test_a_full_week_is_refused_and_weeks_with_room_are_suggested(self):
        week = (self.day - self.cycle.starts_on).days // 7 + 1
        for i in range(6):
            GrowthTask.objects.create(
                cycle=self.cycle,
                week=week,
                scheduled_for=self.day,
                channel="outreach_email",
                tactic="listicle_inclusion",
                title=f"t{i}",
                target=f"site{i}.com",
            )
        result = self.add()
        self.assertEqual(result.failure, Failure.LIMIT)
        self.assertIn("Weeks with room", result.hint)

    def test_no_open_plan_means_nothing_is_added(self):
        GrowthCycle.objects.filter(pk=self.cycle.pk).update(status=GrowthCycle.Status.COMPLETED)
        self.assertEqual(self.add().failure, Failure.UNAVAILABLE)

    def test_automatic_and_unrunnable_tactics_are_not_offered(self):
        tactics = plan_tools.plannable_tactics()
        for automatic in ("satellite_article", "satellite_refresh", "social_post", "entity_schema"):
            self.assertNotIn(automatic, tactics)


@override_settings(GROWTH_AGENT_ROUTINES_ENABLED=True)
class SchedulerTests(RunsTestCase):
    def test_a_due_routine_is_queued_once_a_day(self):
        AgentRoutine.objects.create(
            program=self.program, key=routines.WEEKLY_CONTENT_REVIEW, weekday=self.today.weekday()
        )
        with mock.patch(DISPATCH) as dispatch:
            first = scheduler.enqueue_due(self.program, self.today)
            again = scheduler.enqueue_due(self.program, self.today)
        self.assertEqual((len(first), len(again)), (1, 0))
        dispatch.assert_called_once_with(first[0].id)
        run = first[0]
        self.assertEqual((run.trigger, run.max_steps), (AgentRun.Trigger.SCHEDULE, 16))

    def test_routines_off_or_on_another_day_or_without_a_plan_are_not_queued(self):
        routine = AgentRoutine.objects.create(
            program=self.program, key=routines.WEEKLY_CONTENT_REVIEW, weekday=(self.today.weekday() + 1) % 7
        )
        with mock.patch(DISPATCH):
            self.assertEqual(scheduler.enqueue_due(self.program, self.today), [])
            AgentRoutine.objects.filter(pk=routine.pk).update(weekday=self.today.weekday(), enabled=False)
            self.assertEqual(scheduler.enqueue_due(self.program, self.today), [])
            AgentRoutine.objects.filter(pk=routine.pk).update(enabled=True)
            GrowthCycle.objects.update(status=GrowthCycle.Status.COMPLETED)
            self.assertEqual(scheduler.enqueue_due(self.program, self.today), [])

    def test_one_active_run_per_brand_for_manual_starts(self):
        now = timezone.now()
        with mock.patch(DISPATCH):
            run = scheduler.start_manual(self.program, routines.WEEKLY_CONTENT_REVIEW, PRO_EMAIL, now)
            with self.assertRaises(scheduler.RunError):
                scheduler.start_manual(self.program, routines.WEEKLY_CONTENT_REVIEW, PRO_EMAIL, now)
        self.assertEqual((run.trigger, run.requested_by_email), (AgentRun.Trigger.MANUAL, PRO_EMAIL))

    def test_paused_brands_and_unknown_routines_cannot_start(self):
        with self.assertRaises(scheduler.RunError):
            scheduler.start_manual(self.program, "make_money_fast", PRO_EMAIL, timezone.now())
        GrowthProgram.objects.filter(pk=self.program.pk).update(status=GrowthProgram.Status.PAUSED)
        self.program.refresh_from_db()
        with self.assertRaises(scheduler.RunError):
            scheduler.start_manual(self.program, routines.WEEKLY_CONTENT_REVIEW, PRO_EMAIL, timezone.now())


class RoutinesSwitchedOffTests(RunsTestCase):
    def test_nothing_is_scheduled_until_switched_on_but_the_owner_can_still_run_one(self):
        AgentRoutine.objects.create(
            program=self.program, key=routines.WEEKLY_CONTENT_REVIEW, weekday=self.today.weekday()
        )
        with override_settings(GROWTH_AGENT_ROUTINES_ENABLED=False), mock.patch(DISPATCH):
            self.assertEqual(scheduler.enqueue_due(self.program, self.today), [])
            run = scheduler.start_manual(
                self.program, routines.WEEKLY_CONTENT_REVIEW, PRO_EMAIL, timezone.now()
            )
        self.assertEqual(run.trigger, AgentRun.Trigger.MANUAL)


class RunnerTests(RunsTestCase):
    def queued_run(self):
        with mock.patch(DISPATCH):
            return scheduler.start_manual(
                self.program, routines.WEEKLY_CONTENT_REVIEW, PRO_EMAIL, timezone.now()
            )

    def execute(self, run, turns):
        return runner.execute(run.id, model=ScriptedModel(turns), today=self.today)

    def test_a_run_reads_adds_a_task_verifies_and_succeeds(self):
        run = self.execute(
            self.queued_run(),
            [
                scripted_turn(scripted_call("get_plan")),
                scripted_turn(scripted_call("add_calendar_task", self.task_args()), cost_usd=0.01),
                scripted_turn(
                    scripted_call(FINISH_TOOL, {"summary": "Added a comparison page for a lost prompt."})
                ),
            ],
        )
        run.refresh_from_db()
        self.assertEqual(run.status, AgentRun.Status.SUCCEEDED)
        self.assertEqual((run.stop_reason, run.steps), ("finished", 3))
        self.assertEqual(len(run.changed_task_ids), 1)
        self.assertIn("comparison page", run.summary)
        self.assertEqual(
            list(run.step_rows.values_list("tool", "verdict")),
            [
                ("get_plan", AgentRunStep.Verdict.RAN),
                ("add_calendar_task", AgentRunStep.Verdict.RAN),
            ],
        )
        self.assertTrue(AgentActionLog.objects.filter(action=runner.RUN_FINISHED).exists())

    def test_a_run_cannot_use_owner_only_tools(self):
        run = self.execute(
            self.queued_run(),
            [
                scripted_turn(scripted_call("pause_program")),
                scripted_turn(scripted_call("skip_tasks", {"task_ids": []})),
            ],
        )
        run.refresh_from_db()
        self.program.refresh_from_db()
        self.assertEqual(self.program.status, GrowthProgram.Status.ACTIVE)
        self.assertEqual(run.status, AgentRun.Status.STOPPED)
        self.assertEqual(set(run.step_rows.values_list("verdict", flat=True)), {AgentRunStep.Verdict.REFUSED})

    def test_a_claimed_change_that_did_not_land_needs_review(self):
        run = self.queued_run()
        turns = [
            scripted_turn(scripted_call("add_calendar_task", self.task_args())),
            scripted_turn(scripted_call(FINISH_TOOL, {"summary": "Added one."})),
        ]
        with mock.patch.object(runner, "tasks_exist", return_value=False):
            self.execute(run, turns)
        run.refresh_from_db()
        self.assertEqual(run.status, AgentRun.Status.NEEDS_REVIEW)

    def test_model_failure_and_crashes_leave_a_final_state(self):
        failed = self.execute(self.queued_run(), [ModelTurn(ok=False)])
        failed.refresh_from_db()
        self.assertEqual(failed.status, AgentRun.Status.FAILED)
        crashing = self.queued_run_after(failed)
        with mock.patch.object(runner.context, "messages_for", side_effect=RuntimeError("boom")):
            self.execute(crashing, [])
        crashing.refresh_from_db()
        self.assertEqual((crashing.status, crashing.error), (AgentRun.Status.FAILED, runner.CRASHED))

    def queued_run_after(self, _previous):
        with mock.patch(DISPATCH):
            return scheduler.start_manual(
                self.program, routines.WEEKLY_CONTENT_REVIEW, PRO_EMAIL, timezone.now() + timedelta(minutes=1)
            )

    def test_a_run_is_executed_once_however_often_it_is_dispatched(self):
        run = self.queued_run()
        self.execute(run, [scripted_turn(scripted_call(FINISH_TOOL, {"summary": "ok"}))])
        self.assertIsNone(self.execute(run, []))

    def test_secrets_in_arguments_are_never_stored(self):
        run = self.execute(
            self.queued_run(),
            [scripted_turn(scripted_call("get_plan", {"api_key": "sk-123", "note": "x" * 900}))],
        )
        step = run.step_rows.get()
        self.assertEqual(step.arguments["api_key"], runner.REDACTED)
        self.assertEqual(len(step.arguments["note"]), runner.MAX_ARGUMENT_CHARS)


class RecoveryTests(RunsTestCase):
    def test_a_run_left_running_by_a_dead_worker_fails_as_stale(self):
        long_ago = timezone.now() - timedelta(hours=2)
        run = AgentRun.objects.create(
            program=self.program,
            routine_key=routines.WEEKLY_CONTENT_REVIEW,
            trigger=AgentRun.Trigger.SCHEDULE,
            status=AgentRun.Status.RUNNING,
            idempotency_key="k1",
            max_steps=16,
            max_cost_usd=0.5,
            max_seconds=600,
            started_at=long_ago,
        )
        fresh = AgentRun.objects.create(
            program=self.program,
            routine_key=routines.WEEKLY_CONTENT_REVIEW,
            trigger=AgentRun.Trigger.SCHEDULE,
            status=AgentRun.Status.RUNNING,
            idempotency_key="k2",
            max_steps=16,
            max_cost_usd=0.5,
            max_seconds=600,
            started_at=timezone.now(),
        )
        self.assertEqual(recovery.fail_stale(timezone.now()), 1)
        run.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual((run.status, run.stop_reason), (AgentRun.Status.FAILED, recovery.STALE_REASON))
        self.assertEqual(fresh.status, AgentRun.Status.RUNNING)

    def test_a_queued_run_that_lost_its_message_is_dispatched_again(self):
        run = AgentRun.objects.create(
            program=self.program,
            routine_key=routines.WEEKLY_CONTENT_REVIEW,
            trigger=AgentRun.Trigger.SCHEDULE,
            idempotency_key="k3",
            max_steps=16,
            max_cost_usd=0.5,
            max_seconds=600,
        )
        AgentRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(hours=1))
        with mock.patch("apps.growth_agent.services.runs.recovery.dispatch_run") as dispatch:
            self.assertEqual(recovery.requeue_lost(timezone.now()), 1)
        dispatch.assert_called_once_with(run.id)


class RunsApiTests(RunsTestCase):
    def path(self, *rest, slug=None):
        return "/".join([f"/api/growth/programs/{slug or self.pro_org.slug}", *rest]) + "/"

    def send(self, method, path, email, data=None, query=""):
        """A signed request; the signature covers the path, not the query string."""
        self._body = data or {}
        return self.signed(method, path + query, email, sign_path=path)

    def test_start_list_and_read_a_run(self):
        with mock.patch(DISPATCH):
            started = self.send(
                "POST", self.path("runs"), PRO_EMAIL, data={"routine": routines.WEEKLY_CONTENT_REVIEW}
            )
        self.assertEqual(started.status_code, 202, started.data)
        run_id = started.data["run"]["id"]
        listed = self.signed("GET", self.path("runs"), PRO_EMAIL)
        self.assertEqual([r["id"] for r in listed.data["runs"]], [run_id])
        self.assertEqual(listed.data["runs"][0]["routine_title"], "Weekly content review")
        detail = self.signed("GET", self.path("runs", str(run_id)), PRO_EMAIL)
        self.assertEqual(detail.data["run"]["step_rows"], [])

    def test_a_second_start_while_one_runs_is_a_conflict(self):
        with mock.patch(DISPATCH):
            self.send("POST", self.path("runs"), PRO_EMAIL, data={"routine": routines.WEEKLY_CONTENT_REVIEW})
            again = self.send(
                "POST", self.path("runs"), PRO_EMAIL, data={"routine": routines.WEEKLY_CONTENT_REVIEW}
            )
        self.assertEqual((again.status_code, again.data["code"]), (409, "run_not_started"))

    def test_runs_are_paged_newest_first(self):
        for i in range(3):
            AgentRun.objects.create(
                program=self.program,
                routine_key=routines.WEEKLY_CONTENT_REVIEW,
                trigger=AgentRun.Trigger.SCHEDULE,
                idempotency_key=f"p{i}",
                max_steps=16,
                max_cost_usd=0.5,
                max_seconds=600,
            )
        first = self.send("GET", self.path("runs"), PRO_EMAIL, query="?limit=2")
        self.assertEqual(len(first.data["runs"]), 2)
        rest = self.send(
            "GET", self.path("runs"), PRO_EMAIL, query=f"?limit=2&before={first.data['next_before']}"
        )
        self.assertEqual((len(rest.data["runs"]), rest.data["next_before"]), (1, None))

    def test_routines_can_be_switched_off_and_moved(self):
        listed = self.signed("GET", self.path("routines"), PRO_EMAIL)
        self.assertEqual([r["key"] for r in listed.data["routines"]], [routines.WEEKLY_CONTENT_REVIEW])
        changed = self.send(
            "PATCH",
            self.path("routines", routines.WEEKLY_CONTENT_REVIEW),
            PRO_EMAIL,
            data={"enabled": False, "weekday": 3},
        )
        self.assertEqual((changed.data["routine"]["enabled"], changed.data["routine"]["weekday"]), (False, 3))
        bad = self.send(
            "PATCH", self.path("routines", routines.WEEKLY_CONTENT_REVIEW), PRO_EMAIL, data={"weekday": 9}
        )
        self.assertEqual(bad.status_code, 400)

    def test_another_owner_sees_nothing(self):
        run = AgentRun.objects.create(
            program=self.program,
            routine_key=routines.WEEKLY_CONTENT_REVIEW,
            trigger=AgentRun.Trigger.SCHEDULE,
            idempotency_key="mine",
            max_steps=16,
            max_cost_usd=0.5,
            max_seconds=600,
        )
        for method, path in (
            ("GET", self.path("runs")),
            ("GET", self.path("runs", str(run.id))),
            ("POST", self.path("runs")),
            ("GET", self.path("routines")),
        ):
            response = self.send(method, path, OTHER_EMAIL, data={"routine": routines.WEEKLY_CONTENT_REVIEW})
            self.assertIn(response.status_code, (403, 404), (method, path))
        other_program = GrowthProgram.objects.create(
            organization=self.other_org, created_by_email=OTHER_EMAIL
        )
        self.assertNotEqual(other_program.pk, self.program.pk)
        foreign = self.signed("GET", self.path("runs", str(run.id), slug=self.other_org.slug), OTHER_EMAIL)
        self.assertIn(foreign.status_code, (403, 404))


class AgentStatusTests(RunsTestCase):
    def test_status_lists_connected_tools_and_the_tool_count(self):
        response = self.signed("GET", f"/api/growth/programs/{self.pro_org.slug}/agent-status/", PRO_EMAIL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["connected"], [])  # nothing connected in a fresh test brand
        self.assertEqual(response.data["tools"], len(policy.CHAT.allowed_names()))

    def test_another_owner_gets_nothing(self):
        response = self.signed("GET", f"/api/growth/programs/{self.pro_org.slug}/agent-status/", OTHER_EMAIL)
        self.assertIn(response.status_code, (403, 404))


DISPATCH_PREPARE = "apps.growth_agent.analysis_tasks.dispatch_prepare"


class DraftOutreachTests(RunsTestCase):
    def setUp(self):
        super().setUp()
        from ..models import PositioningReport

        PositioningReport.objects.create(
            program=self.program,
            status=PositioningReport.Status.COMPLETE,
            headline={"citations_analysed": 1240},
            citation_gaps=[
                {
                    "domain": "forbes.com",
                    "source_type": "listicle",
                    "prompts": 6,
                    "example_urls": ["https://forbes.com/top-crms"],
                },
                {"domain": "g2.com", "source_type": "review_site", "prompts": 5},
                {"domain": "techradar.com", "source_type": "publisher", "prompts": 3},
                {"domain": "youtube.com", "source_type": "video", "prompts": 2},
            ],
        )

    def draft(self, **args):
        from ..services.agent import outreach_tools

        with mock.patch(DISPATCH_PREPARE) as dispatch:
            result = outreach_tools.draft_outreach(self.program, args)
        return result, dispatch

    def test_drafts_for_cited_pages_that_a_channel_can_pitch(self):
        result, dispatch = self.draft()
        self.assertEqual(result.data["cited_pages_found"], 3)  # the review site needs a human: left out
        tasks = GrowthTask.objects.filter(pk__in=result.changed).order_by("id")
        self.assertEqual([t.target for t in tasks], ["forbes.com", "techradar.com", "youtube.com"])
        self.assertEqual(tasks[0].target_url, "https://forbes.com/top-crms")
        self.assertEqual({t.status for t in tasks}, {GrowthTask.Status.PLANNED})
        self.assertEqual(dispatch.call_count, 3)

    def test_existing_tasks_are_reused_and_drafted_ones_not_restarted(self):
        GrowthTask.objects.create(
            cycle=self.cycle,
            week=1,
            scheduled_for=self.day,
            channel="outreach_email",
            tactic="listicle_inclusion",
            title="Get listed",
            target="Forbes.com",
            status=GrowthTask.Status.AWAITING_APPROVAL,
        )
        result, dispatch = self.draft(limit=1)
        self.assertEqual((result.data["drafting"], result.data["already_drafted"]), (0, 1))
        dispatch.assert_not_called()
        self.assertEqual(GrowthTask.objects.count(), 1)

    def test_only_the_named_sites_and_at_most_the_limit(self):
        result, _ = self.draft(domains=["TechRadar.com"])
        self.assertEqual(result.data["sites"], ["techradar.com"])
        result, _ = self.draft(limit=99)
        self.assertLessEqual(len(result.changed), 20)

    def test_without_a_report_or_plan_nothing_is_drafted(self):
        GrowthCycle.objects.update(status=GrowthCycle.Status.COMPLETED)
        result, dispatch = self.draft()
        self.assertEqual(result.failure, Failure.UNAVAILABLE)
        dispatch.assert_not_called()

    def test_routine_runs_cannot_draft_outreach(self):
        from ..services.agent import policy as agent_policy

        self.assertNotIn("draft_outreach", agent_policy.ROUTINE.allowed_names())
        self.assertIn("draft_outreach", agent_policy.CHAT.allowed_names())

    def test_the_chat_trace_carries_the_cards_and_headline(self):
        from ..services.chat import agent

        reply = {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "draft_outreach", "arguments": "{}"},
                    }
                ],
            },
            "text": "",
            "tool_calls": [{"id": "c1", "name": "draft_outreach", "arguments": {}}],
            "finish_reason": "tool_calls",
        }
        final = {
            "message": {"role": "assistant", "content": "Drafting."},
            "text": "Drafting.",
            "tool_calls": [],
            "finish_reason": "stop",
        }
        with (
            mock.patch(DISPATCH_PREPARE),
            mock.patch.object(agent, "ask_llm_with_tools", side_effect=[reply, final]),
        ):
            text, trace = agent.run_loop(self.program, [{"role": "system", "content": "s"}])
        self.assertEqual(text, "Drafting.")
        self.assertEqual(trace[0]["stat"], "found 3 cited pages")
        self.assertEqual(len(trace[0]["task_ids"]), 3)
