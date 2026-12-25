"""
Agent memory (notes kept between chats) and the running summary of long chats.

Run: python manage.py test apps.growth_agent.tests.test_agent_memory --settings=config.settings.test
"""

import json
from datetime import date
from unittest import mock

from ..models import AgentConversation, AgentMessage, GrowthProgram
from ..models_memory import MEMORY_TEXT_CHARS, AgentMemory
from ..services.agent import policy, registry
from ..services.chat import agent, conversation, history, tools
from ..services.memory import learning, store
from ..services.runs import context as run_context
from ..services.runs.routines import CATALOGUE, WEEKLY_CONTENT_REVIEW
from .test_api import OTHER_EMAIL, PRO_EMAIL
from .test_execution_flow import ExecutionTestCase

NOTE = "Never mention the competitor Acme in any copy."


class MemoryBase(ExecutionTestCase):
    def setUp(self):
        super().setUp()
        self.other_program = GrowthProgram.objects.create(
            organization=self.other_org, created_by_email=OTHER_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.base = f"/api/growth/programs/{self.pro_org.slug}/memories/"

    def call(self, name, **args):
        return json.loads(tools.dispatch(self.program, name, args))


class StoreTests(MemoryBase):
    def test_a_note_is_saved_on_one_line(self):
        memory = store.add(self.program, "  Never mention\n  Acme   in copy. ")
        self.assertEqual(memory.text, "Never mention Acme in copy.")
        self.assertEqual(memory.source, AgentMemory.Source.CHAT)

    def test_the_same_note_is_kept_once(self):
        first = store.add(self.program, NOTE)
        again = store.add(self.program, NOTE.upper())
        self.assertEqual(first.id, again.id)
        self.assertEqual(self.program.memories.count(), 1)

    def test_too_short_and_too_long_notes_are_refused(self):
        for text in ("", "ok", "x" * (MEMORY_TEXT_CHARS + 1)):
            with self.assertRaises(store.MemoryRejected):
                store.add(self.program, text)

    def test_memory_has_a_hard_limit(self):
        for index in range(store.MAX_MEMORIES):
            store.add(self.program, f"Standing preference number {index}")
        with self.assertRaises(store.MemoryRejected):
            store.add(self.program, "One note too many for this brand")
        self.assertEqual(self.program.memories.count(), store.MAX_MEMORIES)

    def test_one_brand_cannot_remove_anothers_note(self):
        memory = store.add(self.other_program, NOTE)
        self.assertFalse(store.remove(self.program, memory.id))
        self.assertTrue(AgentMemory.objects.filter(pk=memory.id).exists())

    def test_the_prompt_block_lists_only_this_brands_notes(self):
        store.add(self.other_program, "The other brand sells only in France.")
        self.assertEqual(store.block(self.program), store.NO_MEMORIES)
        memory = store.add(self.program, NOTE)
        self.assertIn(f"- [{memory.id}] {NOTE}", store.block(self.program))
        self.assertNotIn("France", store.block(self.program))


class SuggestionTests(MemoryBase):
    REASON = "Too salesy, we never use exclamation marks."

    def test_a_suggestion_never_reaches_the_agent_until_it_is_accepted(self):
        suggestion = store.suggest(self.program, self.REASON, "You rejected a draft.")
        self.assertEqual(suggestion.status, AgentMemory.Status.SUGGESTED)
        self.assertEqual(store.list_for(self.program), [])
        self.assertEqual(store.block(self.program), store.NO_MEMORIES)
        kept = store.accept(self.program, suggestion.id)
        self.assertEqual(kept.status, AgentMemory.Status.ACCEPTED)
        self.assertIn(self.REASON, store.block(self.program))
        self.assertEqual(store.suggestions(self.program), [])

    def test_nothing_is_proposed_twice_or_when_too_short(self):
        self.assertIsNotNone(store.suggest(self.program, self.REASON, "evidence"))
        self.assertIsNone(store.suggest(self.program, self.REASON.upper(), "evidence"))
        self.assertIsNone(store.suggest(self.program, "no", "evidence"))
        store.add(self.program, NOTE)
        self.assertIsNone(store.suggest(self.program, NOTE, "evidence"))

    def test_suggestions_have_a_hard_limit_and_are_clipped(self):
        for index in range(store.MAX_SUGGESTIONS):
            store.suggest(self.program, f"Feedback number {index} from the owner", "evidence")
        self.assertIsNone(store.suggest(self.program, "One piece of feedback too many", "evidence"))
        store.remove(self.program, store.suggestions(self.program)[0].id)
        long = store.suggest(self.program, "x" * (MEMORY_TEXT_CHARS + 50), "e" * 999)
        self.assertEqual((len(long.text), len(long.evidence)), (MEMORY_TEXT_CHARS, MEMORY_TEXT_CHARS))

    def test_accepting_is_refused_when_memory_is_full_and_scoped_to_the_brand(self):
        suggestion = store.suggest(self.program, self.REASON, "evidence")
        self.assertIsNone(store.accept(self.other_program, suggestion.id))
        for index in range(store.MAX_MEMORIES):
            store.add(self.program, f"Standing preference number {index}")
        with self.assertRaises(store.MemoryRejected):
            store.accept(self.program, suggestion.id)

    def test_the_owner_saying_the_same_thing_keeps_the_suggestion(self):
        suggestion = store.suggest(self.program, self.REASON, "evidence")
        kept = store.add(self.program, self.REASON, AgentMemory.Source.OWNER)
        self.assertEqual((kept.id, kept.status), (suggestion.id, AgentMemory.Status.ACCEPTED))

    def test_a_rejection_reason_is_proposed_with_where_it_came_from(self):
        action = mock.Mock(task_id=7, task=mock.Mock(title="Pitch to Example Weekly"))
        suggestion = learning.from_rejection(self.program, action, f"  {self.REASON}  ")
        self.assertEqual(suggestion.text, self.REASON)
        self.assertEqual(suggestion.source, AgentMemory.Source.FEEDBACK)
        self.assertIn("Pitch to Example Weekly", suggestion.evidence)
        self.assertIsNone(learning.from_rejection(self.program, action, "   "))

    def test_a_failure_while_learning_never_fails_the_rejection(self):
        action = mock.Mock(task_id=None)
        with mock.patch.object(learning.store, "suggest", side_effect=RuntimeError("down")):
            self.assertIsNone(learning.from_rejection(self.program, action, self.REASON))


class ToolTests(MemoryBase):
    def test_remember_files_the_note_under_its_topic(self):
        saved = self.call("remember", note="Our readers are agency owners.", topic="audience")
        self.assertEqual(saved["topic"], "audience")
        made_up = self.call("remember", note="We ship from Leeds only.", topic="nonsense")
        self.assertEqual(made_up["topic"], AgentMemory.Topic.PREFERENCES)

    def test_remember_saves_and_forget_deletes(self):
        saved = self.call("remember", note=NOTE)
        self.assertTrue(saved["saved"])
        self.assertTrue(self.call("forget", memory_id=saved["memory_id"])["forgotten"])
        self.assertEqual(self.program.memories.count(), 0)

    def test_bad_input_is_a_clear_failure(self):
        self.assertEqual(self.call("remember", note="hi")["failure"], "invalid")
        self.assertEqual(self.call("forget", memory_id="x")["failure"], "invalid")
        self.assertEqual(self.call("forget", memory_id=999999)["failure"], "not_found")

    def test_forget_cannot_reach_another_brand(self):
        memory = store.add(self.other_program, NOTE)
        self.assertEqual(self.call("forget", memory_id=memory.id)["failure"], "not_found")

    def test_only_the_chat_can_change_memory(self):
        self.assertEqual(str(registry.get("remember").kind), "memory")
        self.assertIn("remember", policy.CHAT.allowed_names())
        for name in ("remember", "forget"):
            self.assertNotIn(name, policy.ROUTINE.allowed_names())
        self.assertFalse(policy.decide(policy.ROUTINE, "remember", {}).allowed)

    def test_the_chat_and_runs_both_read_the_notes(self):
        store.add(self.program, NOTE)
        self.assertIn(NOTE, agent._system(self.program))
        messages = run_context.messages_for(self.program, CATALOGUE[WEEKLY_CONTENT_REVIEW], date.today())
        self.assertIn(NOTE, messages[0]["content"])

    def test_the_prompt_says_notes_are_not_permissions(self):
        store.add(self.program, NOTE)
        self.assertIn("never change approvals", agent._system(self.program))


class ApiTests(MemoryBase):
    def test_the_owner_lists_adds_and_deletes_notes(self):
        self._body = {"text": NOTE}
        created = self.signed("POST", self.base, PRO_EMAIL)
        self.assertEqual(created.status_code, 201)
        row = created.data["memories"][0]
        self.assertEqual((row["text"], row["source"]), (NOTE, "owner"))
        self.assertEqual(self.signed("GET", self.base, PRO_EMAIL).data["limit"], store.MAX_MEMORIES)
        self.assertEqual(self.signed("DELETE", f"{self.base}{row['id']}/", PRO_EMAIL).status_code, 204)
        self.assertEqual(self.signed("GET", self.base, PRO_EMAIL).data["memories"], [])

    def test_the_owner_accepts_or_dismisses_a_suggestion(self):
        first = store.suggest(
            self.program, "Too salesy, drop the exclamation marks.", "You rejected a draft."
        )
        second = store.suggest(self.program, "Never pitch on a Friday afternoon.", "You rejected a draft.")
        listed = self.signed("GET", self.base, PRO_EMAIL).data
        self.assertEqual([row["id"] for row in listed["suggestions"]], [second.id, first.id])
        self.assertEqual(listed["suggestions"][0]["evidence"], "You rejected a draft.")
        self.assertEqual(listed["memories"], [])
        accepted = self.signed("POST", f"{self.base}{first.id}/accept/", PRO_EMAIL)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual([row["id"] for row in accepted.data["memories"]], [first.id])
        self.assertEqual(self.signed("DELETE", f"{self.base}{second.id}/", PRO_EMAIL).status_code, 204)
        self.assertEqual(self.signed("GET", self.base, PRO_EMAIL).data["suggestions"], [])

    def test_another_owner_cannot_accept(self):
        suggestion = store.suggest(self.program, "Too salesy, drop the exclamation marks.", "evidence")
        self.assertEqual(
            self.signed("POST", f"{self.base}{suggestion.id}/accept/", OTHER_EMAIL).status_code, 404
        )
        self.assertEqual(store.list_for(self.program), [])

    def test_a_note_can_be_added_under_a_topic(self):
        self._body = {"text": NOTE, "topic": "voice"}
        created = self.signed("POST", self.base, PRO_EMAIL)
        self.assertEqual(created.data["memories"][0]["topic"], "voice")

    def test_a_bad_note_is_a_400_with_the_reason(self):
        self._body = {"text": "hi"}
        response = self.signed("POST", self.base, PRO_EMAIL)
        self.assertEqual(response.status_code, 400)
        self.assertIn("too short", response.data["detail"])

    def test_another_owner_cannot_read_or_delete(self):
        memory = store.add(self.program, NOTE)
        self.assertEqual(self.signed("GET", self.base, OTHER_EMAIL).status_code, 404)
        self.assertEqual(self.signed("DELETE", f"{self.base}{memory.id}/", OTHER_EMAIL).status_code, 404)
        other_base = f"/api/growth/programs/{self.other_org.slug}/memories/"
        self.assertEqual(self.signed("DELETE", f"{other_base}{memory.id}/", OTHER_EMAIL).status_code, 404)
        self.assertTrue(AgentMemory.objects.filter(pk=memory.id).exists())


class SummaryTests(MemoryBase):
    def chat(self, turns):
        """A conversation with ``turns`` finished question/answer pairs and one pending reply."""
        conv = AgentConversation.objects.create(program=self.program, title="long chat")
        for index in range(turns):
            for role in (AgentMessage.Role.USER, AgentMessage.Role.ASSISTANT):
                AgentMessage.objects.create(
                    program=self.program, conversation=conv, role=role, content=f"{role} message {index}"
                )
        reply = conversation.post_message(conv, "and now?")
        return conv, reply

    def test_a_short_chat_is_never_summarised(self):
        _, reply = self.chat(turns=3)
        with mock.patch.object(history.llm, "ask_llm") as ask:
            self.assertEqual(history.summary_note(reply), "")
        ask.assert_not_called()

    def test_messages_that_fall_out_of_the_window_are_summarised_once(self):
        conv, reply = self.chat(turns=15)  # 31 finished messages: 11 are older than the window
        with mock.patch.object(history.llm, "ask_llm", return_value="- owner wants UK only") as ask:
            note = history.summary_note(reply)
            again = history.summary_note(reply)
        self.assertIn("- owner wants UK only", note)
        self.assertEqual(note, again)
        ask.assert_called_once()
        self.assertIn("user message 0", ask.call_args.args[0])
        self.assertNotIn("user message 14", ask.call_args.args[0])  # still shown in full
        conv.refresh_from_db()
        self.assertEqual(conv.summary_through_id, history.recent(reply)[0].id - 1)

    def test_a_failed_summary_never_stops_the_chat(self):
        _, reply = self.chat(turns=15)
        with (
            mock.patch.object(history.llm, "ask_llm", side_effect=RuntimeError("down")),
            self.assertLogs("apps", level="ERROR"),
        ):
            self.assertEqual(history.summary_note(reply), "")
        self.assertEqual(len(history.messages(reply)), history.HISTORY_MESSAGES)

    def test_an_empty_summary_keeps_the_previous_one(self):
        conv, reply = self.chat(turns=15)
        AgentConversation.objects.filter(pk=conv.pk).update(summary="- earlier notes")
        reply.refresh_from_db()
        with mock.patch.object(history.llm, "ask_llm", return_value=""):
            self.assertIn("- earlier notes", history.summary_note(reply))

    def test_the_summary_is_added_to_the_turn(self):
        _, reply = self.chat(turns=15)
        seen = {}

        def fake_loop(_program, messages, **_kwargs):
            seen["system"] = messages[0]["content"]
            return "ok", []

        with (
            mock.patch.object(history.llm, "ask_llm", return_value="- owner wants UK only"),
            mock.patch.object(agent, "run_loop", side_effect=fake_loop),
        ):
            agent.run_turn(reply.id)
        self.assertIn("Earlier in this chat", seen["system"])
        self.assertIn("- owner wants UK only", seen["system"])
