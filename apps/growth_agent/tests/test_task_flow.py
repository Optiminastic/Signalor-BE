"""
A task's flow on the Calendar: its stage, "working now", and its history.

Run: python manage.py test apps.growth_agent.tests.test_task_flow --settings=config.settings.test
"""

from datetime import timedelta

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from ..models import AgentActionLog, GrowthCycle, GrowthProgram, GrowthTask
from ..services.execution import task_flow
from ..services.scheduling.tick import prepare_queued_key
from .test_api import OTHER_EMAIL, PRO_EMAIL, GrowthApiTestCase


def at(task_status, action_state="", payload=None, *, channel="outreach_email", queued=False):
    return task_flow.position(task_status, action_state, payload or {}, channel=channel, queued=queued)


class PositionTests(SimpleTestCase):
    def test_each_step_of_a_normal_send(self):
        self.assertEqual(at("planned").stage, "planned")
        self.assertEqual(at("planned", queued=True).stage, "drafting")
        self.assertEqual(at("executing").stage, "drafting")
        self.assertEqual(at("awaiting_approval", "awaiting_approval").stage, "review")
        self.assertEqual(at("awaiting_approval", "approved").stage, "sending")
        self.assertEqual(at("executing", "dispatching").stage, "sending")
        done = at("done", "succeeded")
        self.assertEqual((done.stage, done.state), ("done", "complete"))

    def test_where_things_stop(self):
        self.assertEqual((at("skipped").stage, at("skipped").state), ("planned", "failed"))
        self.assertEqual(at("failed", payload={"error": "boom"}).note, "boom")
        self.assertEqual(
            (at("awaiting_approval", "rejected").stage, at("awaiting_approval", "rejected").state),
            ("review", "failed"),
        )
        self.assertEqual(at("awaiting_approval", "failed").stage, "sending")
        self.assertIn("contact", at("awaiting_approval", payload={"needs_contact": {"domain": "x"}}).note)
        self.assertIn("Connect", at("planned", payload={"waiting_for": "Connect WordPress"}).note)

    def test_every_position_names_the_owners_next_step(self):
        steps = {
            "review_draft": at("awaiting_approval", "awaiting_approval"),
            "add_contact": at("awaiting_approval", payload={"needs_contact": {"domain": "x"}}),
            "connect_tool": at("planned", payload={"waiting_for": "Connect WordPress"}),
            "check_outcome": at("awaiting_approval", "needs_reconciliation"),
            "open_draft": at("awaiting_approval", "rejected"),
            "restore": at("skipped"),
            "skip": at("planned"),
            "none": at("executing"),
        }
        for key, pos in steps.items():
            self.assertEqual(pos.step, key)
            self.assertIn(key, task_flow.STEP_LABELS)
        self.assertEqual(at("done", "succeeded").step, "none")
        self.assertEqual(at("awaiting_approval", "approved").step, "none")

    def test_words_follow_the_channel(self):
        article = task_flow.stages_for(at("done", "succeeded", channel="owned_content"), "owned_content")
        self.assertEqual([s["label"] for s in article][-2:], ["Publishing", "Published"])
        email = task_flow.stages_for(at("awaiting_approval", "awaiting_approval"), "outreach_email")
        self.assertEqual([s["state"] for s in email], ["done", "done", "current", "upcoming", "upcoming"])

    def test_working_means_drafting_or_sending_now(self):
        self.assertTrue(task_flow.is_working("executing", "", False))
        self.assertTrue(task_flow.is_working("planned", "", True))
        self.assertTrue(task_flow.is_working("awaiting_approval", "dispatching", False))
        self.assertFalse(task_flow.is_working("awaiting_approval", "awaiting_approval", True))
        self.assertFalse(task_flow.is_working("planned", "", False))

    def test_a_task_waiting_for_a_tool_is_not_working_even_while_rechecked(self):
        # The hourly re-check queues it briefly; that must not read as "working on it now".
        self.assertFalse(task_flow.is_working("planned", "", True, waiting=True))
        pos = at("planned", payload={"waiting_for": "Connect WordPress"}, queued=True)
        self.assertEqual((pos.stage, pos.step), ("drafting", "connect_tool"))
        self.assertIn("Connect WordPress", pos.note)


# The test settings use a dummy cache; "queued to draft" lives in the cache, so use a real one here.
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "task-flow"}}


@override_settings(CACHES=LOCMEM)
class TaskFlowApiTests(GrowthApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        today = timezone.now().date()
        self.program = GrowthProgram.objects.create(
            organization=self.pro_org, created_by_email=PRO_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.cycle = GrowthCycle.objects.create(
            program=self.program, starts_on=today, ends_on=today + timedelta(days=27)
        )
        self.task = GrowthTask.objects.create(
            cycle=self.cycle,
            week=1,
            scheduled_for=today,
            channel="outreach_email",
            tactic="listicle_inclusion",
            title="Get listed on forbes.com",
            target="forbes.com",
        )
        AgentActionLog.objects.create(
            program=self.program,
            task=self.task,
            channel="outreach_email",
            action="contact_not_found",
            outcome=AgentActionLog.Outcome.BLOCKED,
            detail={"domain": "forbes.com"},
        )

    def path(self, slug=None, task_id=None):
        return f"/api/growth/programs/{slug or self.pro_org.slug}/tasks/{task_id or self.task.id}/flow/"

    def test_flow_shows_the_stage_working_flag_and_log(self):
        cache.set(prepare_queued_key(self.task.id), 1, 60)
        data = self.signed("GET", self.path(), PRO_EMAIL).data
        self.assertTrue(data["working"])
        self.assertEqual(data["stage"], "drafting")
        self.assertEqual(data["next_step"], {"key": "none", "label": "Nothing needed from you"})
        self.assertTrue(data["task"]["working"])
        self.assertEqual([e["action"] for e in data["log"]], ["contact_not_found"])
        self.assertIsNone(data["action"])

    def test_the_plan_marks_tasks_the_agent_is_working_on(self):
        cache.set(prepare_queued_key(self.task.id), 1, 60)
        plan = self.signed("GET", f"/api/growth/programs/{self.pro_org.slug}/plan/", PRO_EMAIL).data["plan"]
        self.assertEqual([t["working"] for t in plan["tasks"]], [True])

    def test_another_owner_cannot_read_the_flow(self):
        self.assertEqual(self.signed("GET", self.path(), OTHER_EMAIL).status_code, 404)
        GrowthProgram.objects.create(organization=self.other_org, created_by_email=OTHER_EMAIL)
        self.assertEqual(
            self.signed("GET", self.path(slug=self.other_org.slug), OTHER_EMAIL).status_code, 404
        )
