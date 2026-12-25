"""
Writing to a brand's connected apps: proposed by the agent, written once after the owner approves.

No test reaches Composio: the whole provider is replaced.

Run: python manage.py test apps.growth_agent.tests.test_app_writes --settings=config.settings.test
"""

import json
from unittest import mock

from ..models import GrowthProgram
from ..models_apps import AppWrite
from ..services.agent import policy
from ..services.chat import tools
from ..services.connectors import schema, service, writes
from ..services.connectors.provider import UNREACHABLE, ActionInfo, ConnectorError
from .test_api import OTHER_EMAIL, PRO_EMAIL, GrowthApiTestCase
from .test_connectors import FakeProvider

WRITES_CONFIGURED = "apps.growth_agent.services.connectors.writes.configured"
DELETE = "WEBFLOW_DELETE_ITEM"
READ = "WEBFLOW_LIST_ITEMS"
ARGS = {"item_id": "abc"}
SUMMARY = "Delete the old pricing page from Webflow."


class AppWritesTestCase(GrowthApiTestCase):
    def setUp(self):
        super().setUp()
        self.program = GrowthProgram.objects.create(
            organization=self.pro_org, created_by_email=PRO_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.other_program = GrowthProgram.objects.create(
            organization=self.other_org, created_by_email=OTHER_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.fake = FakeProvider(mine=service.user_id_for(self.pro_org))
        patcher = mock.patch(WRITES_CONFIGURED, return_value=self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.base = f"/api/growth/programs/{self.pro_org.slug}/app-writes/"

    def propose(self, action=DELETE, arguments=None, summary=SUMMARY, program=None):
        return writes.propose(
            program or self.program, action, ARGS if arguments is None else arguments, summary
        )


class ProposeTests(AppWritesTestCase):
    def test_proposing_records_the_change_and_writes_nothing(self):
        write = self.propose()
        self.assertEqual(
            (write.status, write.toolkit, write.arguments), (AppWrite.Status.PENDING, "webflow", ARGS)
        )
        self.assertEqual(write.payload_hash, writes.payload_hash(DELETE, ARGS))
        self.assertEqual(self.fake.executed, [])

    def test_bad_proposals_are_refused(self):
        cases = (
            {"action": READ},  # a read needs no approval and is not a write
            {"action": "NOPE"},
            {"arguments": "not an object"},
            {"arguments": {"body": "x" * (writes.MAX_ARGUMENT_CHARS + 1)}},
            {"summary": "short"},
        )
        for case in cases:
            with self.assertRaises(writes.WriteRefused, msg=case):
                self.propose(**case)
        self.assertFalse(AppWrite.objects.exists())

    def test_an_app_the_brand_has_not_connected_is_refused(self):
        with self.assertRaises(writes.WriteRefused):
            self.propose(program=self.other_program)  # the other brand has Notion, not Webflow

    def test_pending_changes_have_a_hard_limit(self):
        for index in range(writes.MAX_PENDING):
            self.propose(arguments={"item_id": str(index)})
        with self.assertRaises(writes.WriteRefused):
            self.propose(arguments={"item_id": "one too many"})

    def test_only_changing_actions_are_offered_for_a_write(self):
        found = writes.find_write_actions(self.program, "webflow", "delete")
        self.assertEqual([action.slug for action in found], [DELETE])
        with self.assertRaises(ConnectorError):
            writes.find_write_actions(self.program, "notion", "")


NOTION_SCHEMA = {
    "type": "object",
    "required": ["database_id", "properties"],
    "properties": {
        "database_id": {"type": "string"},
        "properties": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "value"],
                "properties": {
                    "name": {"type": "string"},
                    "type": {"type": "string", "enum": ["title", "multi_select"]},
                    "value": {"type": "string"},
                },
            },
        },
    },
}


class SchemaTests(AppWritesTestCase):
    def notion(self):
        action = ActionInfo("WEBFLOW_INSERT_ROW", "Insert row", "", "webflow", False, NOTION_SCHEMA)
        return mock.patch.object(self.fake, "action", return_value=action)

    def test_arguments_the_app_would_refuse_are_caught_before_the_owner_is_asked(self):
        bad = {"database_id": "abc", "properties": [{"name": "Tags", "value": ["Product"]}]}
        with self.notion(), self.assertRaises(writes.WriteRefused) as refused:
            self.propose(action="WEBFLOW_INSERT_ROW", arguments=bad)
        message = str(refused.exception)
        self.assertIn("properties.0.value should be string", message)
        self.assertIn('"database_id"', message)  # the full schema, so the model can fix it
        self.assertFalse(AppWrite.objects.exists())

    def test_arguments_that_fit_are_proposed(self):
        good = {
            "database_id": "abc",
            "properties": [{"name": "Tags", "type": "multi_select", "value": "Product"}],
        }
        with self.notion():
            self.assertEqual(self.propose(action="WEBFLOW_INSERT_ROW", arguments=good).arguments, good)

    def test_the_checker_reports_each_kind_of_mistake_and_allows_what_it_does_not_know(self):
        check = schema.problems
        self.assertEqual(check({"properties": []}, NOTION_SCHEMA), ["database_id is required"])
        wrong_enum = {"database_id": "a", "properties": [{"name": "x", "type": "date", "value": "y"}]}
        self.assertIn("must be one of", check(wrong_enum, NOTION_SCHEMA)[0])
        self.assertEqual(check(True, {"type": "integer"}), ["arguments should be integer, not True"])
        self.assertEqual(check(3, {"anyOf": [{"type": "string"}, {"type": "integer"}]}), [])
        self.assertEqual(check("x", {"type": "something-new"}), [])
        self.assertEqual(check({"a": 1}, {}), [])


class DecideTests(AppWritesTestCase):
    def test_approving_writes_once_as_this_brand_and_keeps_the_result(self):
        write = self.propose()
        done = writes.approve(self.program, write.id, PRO_EMAIL)
        self.assertEqual((done.status, done.decided_by_email), (AppWrite.Status.DONE, PRO_EMAIL))
        self.assertIn("Pricing page", done.result_preview)
        self.assertEqual(self.fake.executed, [(DELETE, service.user_id_for(self.pro_org), ARGS)])
        with self.assertRaises(writes.WriteRefused):
            writes.approve(self.program, write.id, PRO_EMAIL)
        self.assertEqual(len(self.fake.executed), 1)

    def test_rejecting_blocks_it_for_good(self):
        write = self.propose()
        self.assertEqual(writes.reject(self.program, write.id, PRO_EMAIL).status, AppWrite.Status.REJECTED)
        with self.assertRaises(writes.WriteRefused):
            writes.approve(self.program, write.id, PRO_EMAIL)
        self.assertEqual(self.fake.executed, [])

    def test_another_brand_cannot_decide_it(self):
        write = self.propose()
        for decide in (writes.approve, writes.reject):
            with self.assertRaises(writes.WriteRefused):
                decide(self.other_program, write.id, OTHER_EMAIL)
        write.refresh_from_db()
        self.assertEqual(write.status, AppWrite.Status.PENDING)

    def test_a_change_edited_after_it_was_shown_is_refused(self):
        write = self.propose()
        AppWrite.objects.filter(pk=write.pk).update(arguments={"item_id": "something else"})
        with self.assertRaises(writes.WriteRefused):
            writes.approve(self.program, write.id, PRO_EMAIL)
        self.assertEqual(self.fake.executed, [])

    def test_a_refusal_by_the_app_is_recorded_as_failed(self):
        write = self.propose()
        with mock.patch.object(self.fake, "execute", side_effect=ConnectorError("Item not found")):
            failed = writes.approve(self.program, write.id, PRO_EMAIL)
        self.assertEqual((failed.status, failed.error), (AppWrite.Status.FAILED, "Item not found"))

    def test_an_outcome_that_is_not_known_is_never_called_done_or_retried(self):
        write = self.propose()
        with mock.patch.object(self.fake, "execute", side_effect=ConnectorError(UNREACHABLE)) as execute:
            unknown = writes.approve(self.program, write.id, PRO_EMAIL)
        self.assertEqual(unknown.status, AppWrite.Status.UNKNOWN)
        self.assertIn("may or may not", unknown.error)
        execute.assert_called_once()
        with self.assertRaises(writes.WriteRefused):
            writes.approve(self.program, write.id, PRO_EMAIL)

    def test_an_app_disconnected_before_approval_fails_without_a_call(self):
        write = self.propose()
        with mock.patch.object(self.fake, "connections", return_value=[]):
            failed = writes.approve(self.program, write.id, PRO_EMAIL)
        self.assertEqual(failed.status, AppWrite.Status.FAILED)
        self.assertEqual(self.fake.executed, [])


class ToolTests(AppWritesTestCase):
    def call(self, name, **args):
        return json.loads(tools.dispatch(self.program, name, args))

    def test_the_chat_proposes_and_says_nothing_was_written(self):
        result = self.call("propose_app_write", action=DELETE, arguments=ARGS, summary=SUMMARY)
        self.assertTrue(result["proposed"])
        self.assertIn("nothing has been written", result["status"])
        self.assertEqual(self.fake.executed, [])
        self.assertEqual(AppWrite.objects.get(pk=result["write_id"]).status, AppWrite.Status.PENDING)

    def test_a_read_action_or_bad_input_is_a_clear_failure(self):
        self.assertEqual(
            self.call("propose_app_write", action=READ, arguments={}, summary=SUMMARY)["failure"], "invalid"
        )
        self.assertEqual(
            self.call("propose_app_write", action=DELETE, arguments=ARGS, summary="x")["failure"], "invalid"
        )

    def test_finding_actions_that_change_data_points_to_approval(self):
        with mock.patch("apps.growth_agent.services.connectors.service.configured", return_value=self.fake):
            reads = self.call("find_app_actions", app="webflow")
        changes = self.call("find_app_actions", app="webflow", changes=True)
        self.assertEqual([a["action"] for a in reads["actions"]], [READ])
        self.assertEqual([a["action"] for a in changes["actions"]], [DELETE])
        self.assertIn("approve", changes["next"])

    def test_the_agent_can_read_why_a_change_was_refused(self):
        write = self.propose()
        with mock.patch.object(self.fake, "execute", side_effect=ConnectorError("Input should be a string")):
            writes.approve(self.program, write.id, PRO_EMAIL)
        self.propose(program=self.program, arguments={"item_id": "second"})
        changes = self.call("get_app_writes")["changes"]
        self.assertEqual([c["status"] for c in changes], ["Waiting for the owner", "The app refused it"])
        self.assertEqual(changes[1]["error"], "Input should be a string")
        self.assertEqual((changes[1]["arguments"], changes[0]["arguments"]), (ARGS, None))
        self.assertNotIn("Pricing page", json.dumps(changes))

    def test_a_scheduled_run_can_never_propose_a_write(self):
        for run_policy in (policy.ROUTINE, policy.BRIEF):
            self.assertNotIn("propose_app_write", run_policy.allowed_names())
        self.assertIn("propose_app_write", policy.CHAT.allowed_names())


class ApiTests(AppWritesTestCase):
    def test_the_owner_sees_approves_and_rejects(self):
        first, second = self.propose(), self.propose(arguments={"item_id": "second"})
        listed = self.signed("GET", self.base, PRO_EMAIL).data["writes"]
        self.assertEqual([row["id"] for row in listed], [second.id, first.id])
        self.assertEqual(listed[1]["arguments"], ARGS)
        approved = self.signed("POST", f"{self.base}{first.id}/approve/", PRO_EMAIL)
        self.assertEqual((approved.status_code, approved.data["write"]["status"]), (200, "done"))
        rejected = self.signed("POST", f"{self.base}{second.id}/reject/", PRO_EMAIL)
        self.assertEqual(rejected.data["write"]["status"], "rejected")
        again = self.signed("POST", f"{self.base}{first.id}/approve/", PRO_EMAIL)
        self.assertEqual((again.status_code, again.data["code"]), (409, "write_refused"))
        self.assertEqual(len(self.fake.executed), 1)

    def test_another_owner_cannot_see_or_decide(self):
        write = self.propose()
        self.assertEqual(self.signed("GET", self.base, OTHER_EMAIL).status_code, 404)
        self.assertEqual(self.signed("POST", f"{self.base}{write.id}/approve/", OTHER_EMAIL).status_code, 404)
        other_base = f"/api/growth/programs/{self.other_org.slug}/app-writes/"
        crossed = self.signed("POST", f"{other_base}{write.id}/approve/", OTHER_EMAIL)
        self.assertEqual(crossed.status_code, 409)
        self.assertEqual(self.fake.executed, [])
