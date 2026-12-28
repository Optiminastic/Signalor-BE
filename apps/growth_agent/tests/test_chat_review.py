"""
The check on a finished chat reply, and what the chat can put under a reply for
the owner to act on (a question, a connect button, a shortcut).
"""

from __future__ import annotations

from unittest import mock

from django.test import SimpleTestCase

from ..services.agent import app_tools, ask_tools, owner_prompts, policy
from ..services.chat import agent, grounding, review, tools
from .test_chat import LLM, ChatTestCase, final, tool_call
from .test_connectors import ConnectorsTestCase

SNAPSHOT = {"role": "system", "content": "visibility 34.4827 | share 0.345 | last week 30 | this week 42"}


class GroundingToleranceTests(SimpleTestCase):
    def test_a_rounded_figure_is_supported(self):
        self.assertEqual(grounding.ungrounded_numbers("Visibility is 34.5%.", [SNAPSHOT]), [])

    def test_the_difference_and_sum_of_two_figures_are_supported(self):
        self.assertEqual(grounding.ungrounded_numbers("Up 12 points, 72 in total.", [SNAPSHOT]), [])

    def test_an_invented_figure_is_still_caught(self):
        self.assertEqual(grounding.ungrounded_numbers("You got 880 visits.", [SNAPSHOT]), ["880"])

    def test_a_figure_from_an_earlier_reply_is_supported(self):
        earlier = {"role": "assistant", "content": "You have 1,240 citations."}
        self.assertEqual(grounding.ungrounded_numbers("Those 1,240 citations.", [earlier]), [])


class ReviewTests(SimpleTestCase):
    def test_a_clean_reply_passes(self):
        self.assertTrue(review.check("Visibility is 34.5%.", [SNAPSHOT], []).clean)

    def test_a_claim_with_no_change_behind_it_is_flagged(self):
        found = review.check(
            "I've paused outreach.", [SNAPSHOT], [{"tool": "get_plan", "write": False, "ok": True}]
        )
        self.assertEqual(found.unbacked, ["paused"])

    def test_a_claim_is_fine_when_a_change_worked(self):
        trace = [{"tool": "skip_channel", "write": True, "ok": True}]
        self.assertTrue(review.check("I've paused outreach.", [SNAPSHOT], trace).clean)

    def test_a_failed_change_does_not_back_a_claim(self):
        trace = [{"tool": "skip_channel", "write": True, "ok": False}]
        self.assertEqual(review.check("I paused outreach.", [SNAPSHOT], trace).unbacked, ["paused"])

    def test_sending_and_approving_are_never_possible_from_chat(self):
        trace = [{"tool": "skip_channel", "write": True, "ok": True}]
        found = review.check("I have sent the emails. I approved the draft.", [SNAPSHOT], trace)
        self.assertEqual(found.impossible, ["approved", "sent"])

    def test_reporting_what_was_sent_is_not_a_claim(self):
        self.assertTrue(
            review.check("Two emails were sent. I can't approve from chat.", [SNAPSHOT], []).clean
        )

    def test_reading_an_app_or_showing_a_button_is_not_a_change(self):
        for name in ("read_from_app", "find_app_actions", "ask_owner", "offer_connect", "show_shortcut"):
            self.assertNotIn(name, tools.WRITE_TOOLS)
        self.assertIn("propose_app_write", tools.WRITE_TOOLS)


class ReplyCheckTests(ChatTestCase):
    def _run(self, *turns):
        with mock.patch(LLM, side_effect=list(turns)) as llm:
            reply, trace = agent.run_loop(self.program, [dict(SNAPSHOT)])
        return reply, trace, llm

    def test_a_clean_reply_costs_no_extra_call(self):
        reply, trace, llm = self._run(final("Visibility is 34.5%."))
        self.assertEqual((reply, trace, llm.call_count), ("Visibility is 34.5%.", [], 1))

    def test_an_invented_figure_is_sent_back_once_and_corrected(self):
        reply, trace, llm = self._run(final("You got 880 visits."), final("I don't have visits data."))
        self.assertEqual(reply, "I don't have visits data.")
        self.assertEqual(trace, [{"tool": agent.VERIFY_STEP, "write": False, "ok": True}])
        note = llm.call_args.args[0][-1]
        self.assertEqual(note["role"], "user")
        self.assertIn("880", note["content"])

    def test_what_is_still_wrong_is_listed_for_the_owner(self):
        reply, trace, llm = self._run(final("You got 880 visits."), final("You got 880 visits, I think."))
        self.assertEqual(llm.call_count, 2)
        self.assertEqual(
            trace, [{"tool": agent.VERIFY_STEP, "write": False, "ok": False, "unverified": ["880"]}]
        )
        self.assertIn("880", reply)

    def test_a_correction_that_fails_keeps_the_first_reply(self):
        broken = {"message": {}, "text": "", "tool_calls": [], "finish_reason": "no_key"}
        reply, trace, _ = self._run(final("I've paused outreach."), broken)
        self.assertEqual(reply, "I've paused outreach.")
        self.assertEqual(
            trace[-1], {"tool": agent.VERIFY_STEP, "write": False, "ok": False, "unbacked": True}
        )

    def test_correcting_a_figure_may_not_call_tools(self):
        again = tool_call("skip_channel", {"channel": "outreach_email"})
        reply, _, _ = self._run(final("You got 880 visits."), again)
        self.assertEqual(reply, "You got 880 visits.")
        self.outreach.refresh_from_db()
        self.assertNotEqual(self.outreach.status, "skipped")

    def test_a_change_claimed_but_not_made_gets_one_go_at_making_it(self):
        again = tool_call("skip_channel", {"channel": "outreach_email"})
        reply, trace, _ = self._run(final("I've skipped outreach."), again, final("I've skipped outreach."))
        self.outreach.refresh_from_db()
        self.assertEqual((reply, self.outreach.status), ("I've skipped outreach.", "skipped"))
        self.assertEqual([entry["tool"] for entry in trace], ["skip_channel", agent.VERIFY_STEP])
        self.assertTrue(trace[-1]["ok"])

    def test_a_claim_nobody_asked_for_can_be_taken_back(self):
        reply, trace, _ = self._run(final("I've paused outreach."), final("Nothing was changed."))
        self.assertEqual((reply, trace[-1]["ok"]), ("Nothing was changed.", True))

    def test_a_crash_in_the_check_never_costs_the_reply(self):
        with mock.patch.object(review, "check", side_effect=RuntimeError("boom")):
            reply, trace, _ = self._run(final("You got 880 visits."))
        self.assertEqual((reply, trace), ("You got 880 visits.", []))


class EmptyReplyTests(ChatTestCase):
    def _run(self, *turns):
        with mock.patch(LLM, side_effect=list(turns)):
            return agent.run_loop(self.program, [dict(SNAPSHOT)])[0]

    def test_a_reply_with_no_words_is_asked_for_once(self):
        self.assertEqual(self._run(final(""), final("Two drafts wait.")), "Two drafts wait.")
        self.assertEqual(self._run(final(""), final("")), agent.FALLBACK_REPLY)

    def test_a_tool_call_written_as_text_is_never_shown(self):
        written = 'One draft waits.\n<invoke name="show_shortcut">\n<parameter name="place">x</parameter>\n</invoke>'
        self.assertEqual(self._run(final(written)), "One draft waits.")


class AskToolTests(ChatTestCase):
    def test_they_are_chat_only(self):
        for name in ("ask_owner", "offer_connect", "show_shortcut"):
            self.assertIn(name, policy.CHAT.allowed_names())
            self.assertNotIn(name, policy.ROUTINE.allowed_names())
            self.assertNotIn(name, policy.BRIEF.allowed_names())

    def test_a_question_carries_its_choices(self):
        result = ask_tools.ask_owner(
            self.program,
            {"question": "Pause what?", "options": ["Outreach only", "Everything", "Everything"]},
        )
        self.assertEqual(
            result.prompt,
            {"kind": "question", "text": "Pause what?", "options": ["Outreach only", "Everything"]},
        )

    def test_a_question_needs_two_choices(self):
        self.assertFalse(ask_tools.ask_owner(self.program, {"question": "Sure?", "options": ["Yes"]}).ok)

    def test_a_connect_button_is_only_for_tools_we_know(self):
        shown = ask_tools.offer_connect(self.program, {"tool": "hunter"})
        self.assertEqual(
            (shown.prompt["kind"], shown.prompt["name"], shown.prompt["via"]),
            ("connect", "Hunter", "integrations"),
        )
        self.assertFalse(ask_tools.offer_connect(self.program, {"tool": "salesforce"}).ok)

    def test_a_shortcut_is_only_to_screens_that_exist(self):
        shown = ask_tools.show_shortcut(self.program, {"place": "approvals", "reason": "Two drafts wait."})
        self.assertEqual(
            shown.prompt,
            {
                "kind": "shortcut",
                "label": "Approvals",
                "target": "tab",
                "key": "approvals",
                "text": "Two drafts wait.",
            },
        )
        self.assertFalse(ask_tools.show_shortcut(self.program, {"place": "billing"}).ok)

    def test_the_card_reaches_the_reply_but_not_the_model(self):
        ask = tool_call("show_shortcut", {"place": "approvals"})
        with mock.patch(LLM, side_effect=[ask, final("Two drafts are waiting.")]) as llm:
            _, trace = agent.run_loop(self.program, [dict(SNAPSHOT)])
        self.assertEqual(trace[0]["prompt"]["key"], "approvals")
        self.assertFalse(trace[0]["write"])
        seen_by_model = llm.call_args.args[0][-1]["content"]
        self.assertNotIn("shortcut", seen_by_model)


class AppLogoTests(ChatTestCase):
    def test_a_step_names_the_app_it_used(self):
        calls = [
            tool_call("find_app_actions", {"app": "Notion", "query": "pages"}),
            tool_call("read_from_app", {"action": "NOTION_FETCH_PAGE", "arguments": {}}),
            tool_call("get_plan", {}),
            final("Done."),
        ]
        with mock.patch(LLM, side_effect=calls):
            _, trace = agent.run_loop(self.program, [dict(SNAPSHOT)])
        self.assertEqual([entry.get("app") for entry in trace], ["notion", "notion", None])

    def test_an_odd_app_name_is_left_out(self):
        calls = [tool_call("find_app_actions", {"app": "../etc"}), final("Done.")]
        with mock.patch(LLM, side_effect=calls):
            _, trace = agent.run_loop(self.program, [dict(SNAPSHOT)])
        self.assertNotIn("app", trace[0])


class ConnectPromptTests(ConnectorsTestCase):
    def test_an_app_that_is_not_connected_comes_with_a_connect_button(self):
        result = app_tools.find_app_actions(self.program, {"app": "notion", "query": "pages"})
        self.assertFalse(result.ok)
        self.assertEqual(result.prompt, owner_prompts.connect("notion"))
        self.assertEqual(result.prompt["via"], "app")

    def test_a_connected_app_is_not_offered_again(self):
        result = ask_tools.offer_connect(self.program, {"tool": "webflow"})
        self.assertFalse(result.ok)
        self.assertIn("already connected", result.message)
