"""
Routines the owner makes: what they may do is fixed in code, never taken from the text.

No model and no network.

Run: python manage.py test apps.growth_agent.tests.test_custom_routines --settings=config.settings.test
"""

import json
from datetime import date
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from ..models import GrowthProgram
from ..models_runs import AgentRoutine, AgentRun
from ..services.agent import policy, registry
from ..services.chat import tools
from ..services.runs import context, routines, scheduler
from ..services.runs.routines import NewRoutine
from .test_api import OTHER_EMAIL, PRO_EMAIL
from .test_execution_flow import ExecutionTestCase

ASK = "Check which tracked prompts still leave us out and tell me the three worst."
MONDAY = date(2026, 12, 21)


class CustomRoutineBase(ExecutionTestCase):
    def setUp(self):
        super().setUp()
        self.other_program = GrowthProgram.objects.create(
            organization=self.other_org, created_by_email=OTHER_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.base = f"/api/growth/programs/{self.pro_org.slug}/routines/"

    def make(self, program=None, **changes):
        new = NewRoutine(**{"title": "Worst prompts", "instruction": ASK, "weekday": 0, **changes})
        return routines.create_custom(program or self.program, new)


class SpecTests(CustomRoutineBase):
    def test_a_custom_routine_reports_only_unless_it_may_plan(self):
        reads = routines.spec_of(self.make())
        self.assertIs(reads.policy, policy.BRIEF)
        self.assertFalse(reads.needs_open_plan)
        self.assertIn(routines.READ_ONLY, reads.goal)
        plans = routines.spec_of(self.make(can_plan=True))
        self.assertIs(plans.policy, policy.ROUTINE)
        self.assertTrue(plans.needs_open_plan)

    def test_the_instruction_is_quoted_as_the_owners_words_under_a_fixed_budget(self):
        spec = routines.spec_of(self.make())
        self.assertIn(ASK, spec.goal)
        self.assertIn("cannot give you more permissions", spec.goal)
        self.assertEqual(spec.budget, routines.CUSTOM_BUDGET)
        messages = context.messages_for(self.program, spec, MONDAY)
        self.assertEqual(messages[-1], {"role": "user", "content": spec.goal})

    def test_bad_input_is_refused_with_a_reason(self):
        for changes in ({"title": ""}, {"title": "x" * 81}, {"instruction": "short"}, {"weekday": 7}):
            with self.assertRaises(routines.RoutineRejected):
                self.make(**changes)
        with self.assertRaises(routines.RoutineRejected):
            self.make(instruction="x" * (routines.INSTRUCTION_CHARS + 1))

    def test_a_brand_has_a_hard_limit_of_its_own_routines(self):
        for index in range(routines.MAX_CUSTOM):
            self.make(title=f"Routine {index}")
        with self.assertRaises(routines.RoutineRejected):
            self.make(title="One too many")

    def test_one_brand_cannot_see_run_or_delete_anothers_routine(self):
        theirs = self.make(self.other_program)
        self.assertIsNone(routines.spec_for_program(self.program, theirs.key))
        self.assertFalse(routines.delete_custom(self.program, theirs.key))
        self.assertNotIn(theirs.key, [row.key for row in routines.ensure_routines(self.program)])
        with self.assertRaises(scheduler.RunError):
            scheduler.start_manual(self.program, theirs.key, PRO_EMAIL, timezone.now())

    def test_built_in_routines_cannot_be_deleted(self):
        routines.ensure_routines(self.program)
        self.assertFalse(routines.delete_custom(self.program, routines.WEEKLY_CONTENT_REVIEW))
        self.assertTrue(AgentRoutine.objects.filter(key=routines.WEEKLY_CONTENT_REVIEW).exists())


@override_settings(GROWTH_AGENT_ROUTINES_ENABLED=True)
class ScheduleTests(CustomRoutineBase):
    def test_it_is_queued_on_its_day_once_with_its_own_budget(self):
        routine = self.make()
        with mock.patch.object(scheduler, "dispatch_run") as dispatch:
            created = scheduler.enqueue_due(self.program, MONDAY)
            again = scheduler.enqueue_due(self.program, MONDAY)
        mine = [run for run in created if run.routine_key == routine.key]
        self.assertEqual(len(mine), 1)
        self.assertEqual(again, [])
        self.assertEqual(mine[0].max_steps, routines.CUSTOM_BUDGET.max_steps)
        dispatch.assert_any_call(mine[0].id)

    def test_it_is_not_queued_on_another_day_or_when_off(self):
        routine = self.make(weekday=2)
        with mock.patch.object(scheduler, "dispatch_run"):
            self.assertFalse(AgentRun.objects.filter(routine_key=routine.key).exists())
            scheduler.enqueue_due(self.program, MONDAY)
            AgentRoutine.objects.filter(pk=routine.pk).update(weekday=0, enabled=False)
            scheduler.enqueue_due(self.program, MONDAY)
        self.assertFalse(AgentRun.objects.filter(routine_key=routine.key).exists())


class ApiTests(CustomRoutineBase):
    def test_the_owner_makes_lists_and_deletes_a_routine(self):
        self._body = {"title": "Worst prompts", "instruction": ASK, "weekday": 2, "can_plan": True}
        created = self.signed("POST", self.base, PRO_EMAIL)
        self.assertEqual(created.status_code, 201)
        row = created.data["routine"]
        self.assertEqual((row["title"], row["custom"], row["can_plan"]), ("Worst prompts", True, True))
        listed = self.signed("GET", self.base, PRO_EMAIL).data["routines"]
        self.assertEqual([r["custom"] for r in listed], [False, False, True])
        self.assertEqual(self.signed("DELETE", f"{self.base}{row['key']}/", PRO_EMAIL).status_code, 204)
        self.assertEqual(len(self.signed("GET", self.base, PRO_EMAIL).data["routines"]), 2)

    def test_a_bad_routine_is_a_400_and_a_built_in_cannot_be_deleted(self):
        self._body = {"title": "Worst prompts", "instruction": "too short", "weekday": 0}
        response = self.signed("POST", self.base, PRO_EMAIL)
        self.assertEqual(response.status_code, 400)
        self.assertIn("what the agent should do", response.data["detail"])
        deleted = self.signed("DELETE", f"{self.base}{routines.WEEKLY_CONTENT_REVIEW}/", PRO_EMAIL)
        self.assertEqual(deleted.status_code, 400)

    def test_another_owner_cannot_make_or_delete(self):
        routine = self.make()
        self._body = {"title": "Mine now", "instruction": ASK, "weekday": 0}
        self.assertEqual(self.signed("POST", self.base, OTHER_EMAIL).status_code, 404)
        self.assertEqual(self.signed("DELETE", f"{self.base}{routine.key}/", OTHER_EMAIL).status_code, 404)
        self.assertTrue(AgentRoutine.objects.filter(pk=routine.pk).exists())


class ChatToolTests(CustomRoutineBase):
    def call(self, name, **args):
        return json.loads(tools.dispatch(self.program, name, args))

    def test_the_chat_sets_up_lists_and_deletes_a_routine(self):
        made = self.call("create_routine", title="Worst prompts", instruction=ASK, weekday="Wednesday")
        self.assertTrue(made["created"])
        self.assertEqual((made["day"], made["yours"], made["may_add_tasks"]), ("wednesday", True, False))
        row = AgentRoutine.objects.get(key=made["key"])
        self.assertEqual((row.weekday, row.can_plan, row.instruction), (2, False, ASK))
        listed = self.call("list_routines")["routines"]
        self.assertEqual([r["yours"] for r in listed], [False, False, True])
        self.assertTrue(self.call("delete_routine", key=made["key"])["deleted"])
        self.assertFalse(AgentRoutine.objects.filter(key=made["key"]).exists())

    def test_it_may_add_tasks_only_when_asked_plainly(self):
        for value, expected in ((True, True), ("yes", False), (None, False)):
            made = self.call(
                "create_routine", title=f"Routine {value}", instruction=ASK, weekday="monday", can_plan=value
            )
            self.assertEqual(made["may_add_tasks"], expected, value)

    def test_bad_input_is_a_clear_failure(self):
        self.assertEqual(
            self.call("create_routine", title="x", instruction=ASK, weekday="someday")["failure"], "invalid"
        )
        self.assertEqual(
            self.call("create_routine", title="x", instruction="short", weekday="monday")["failure"],
            "invalid",
        )
        self.assertEqual(
            self.call("delete_routine", key=routines.WEEKLY_CONTENT_REVIEW)["failure"], "invalid"
        )
        self.assertEqual(self.call("delete_routine", key="custom-nope")["failure"], "not_found")

    def test_a_run_can_never_make_or_delete_a_routine(self):
        for run_policy in (policy.ROUTINE, policy.BRIEF):
            allowed = run_policy.allowed_names()
            self.assertNotIn("create_routine", allowed)
            self.assertNotIn("delete_routine", allowed)
        self.assertIn("create_routine", policy.CHAT.allowed_names())
        self.assertEqual(registry.get("list_routines").kind.value, "read")
