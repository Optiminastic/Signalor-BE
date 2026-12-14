"""
The shared agent runtime: tool kinds and policy, results, transcript bounds and the loop.

The model is always the scripted one: no network, deterministic turns.

Run: python manage.py test apps.growth_agent.tests.test_agent_runtime --settings=config.settings.test
"""

import json
from dataclasses import replace
from unittest import mock

from django.test import SimpleTestCase

from ..models import GrowthProgram
from ..services.agent import policy, registry, stats, transcript
from ..services.agent.budget import Budget, StopReason
from ..services.agent.loop import FINISH_TOOL, LoopConfig, drive
from ..services.agent.model import ModelTurn, ScriptedModel, scripted_call, scripted_turn
from ..services.agent.results import Failure, ToolKind, ToolResult, render
from .test_api import PRO_EMAIL, GrowthApiTestCase

ROOMY = Budget(max_steps=10, max_cost_usd=1.0, max_seconds=60)


class RegistryTests(SimpleTestCase):
    def test_every_tool_has_a_kind_and_a_unique_name(self):
        self.assertEqual(len(registry.names()), len(set(registry.names())))
        for tool in registry.TOOLS:
            self.assertIsInstance(tool.kind, ToolKind, tool.name)

    def test_nothing_that_sends_or_publishes_is_a_tool(self):
        # External work only happens through channel drafts the owner approves.
        for name in registry.names():
            self.assertFalse(name.startswith(("send", "publish", "post_", "approve")), name)

    def test_unknown_tool_suggests_the_nearest_names(self):
        result = registry.unknown("get_plann", registry.names())
        self.assertEqual(result.failure, Failure.NOT_FOUND)
        self.assertIn("get_plan", result.hint)


class PolicyTests(SimpleTestCase):
    def test_routine_runs_only_read_and_plan(self):
        kinds = {registry.get(n).kind for n in policy.ROUTINE.allowed_names()}
        self.assertEqual(kinds, {ToolKind.READ, ToolKind.PLAN})
        self.assertNotIn("pause_program", policy.ROUTINE.allowed_names())
        self.assertNotIn("check_ranks_now", policy.ROUTINE.allowed_names())

    def test_chat_may_use_every_tool_and_the_web_only_with_search_on(self):
        self.assertEqual(set(policy.CHAT_WITH_SEARCH.allowed_names()), set(registry.names()))
        self.assertEqual(set(registry.names()) - set(policy.CHAT.allowed_names()), {"search_web"})
        self.assertNotIn("search_web", policy.ROUTINE.allowed_names())

    def test_a_kind_outside_the_policy_is_refused(self):
        decision = policy.decide(policy.ROUTINE, "skip_tasks", {})
        self.assertEqual(decision.refusal.failure, Failure.NOT_ALLOWED)

    def test_per_tool_limits_hold(self):
        limit = policy.RUN_MAX_NEW_TASKS
        self.assertTrue(
            policy.decide(policy.ROUTINE, "add_calendar_task", {"add_calendar_task": limit - 1}).allowed
        )
        refused = policy.decide(policy.ROUTINE, "add_calendar_task", {"add_calendar_task": limit})
        self.assertEqual(refused.refusal.failure, Failure.LIMIT)


class ResultAndTranscriptTests(SimpleTestCase):
    def test_success_data_stays_at_the_top_level(self):
        self.assertEqual(json.loads(render(ToolResult.success({"updated": 2}))), {"updated": 2})

    def test_failures_carry_their_kind_and_hint(self):
        payload = json.loads(render(ToolResult.fail(Failure.LIMIT, "Full.", "Try week 3.")))
        self.assertEqual(payload, {"error": "Full.", "failure": "limit", "hint": "Try week 3."})

    def test_large_results_are_truncated_and_marked(self):
        payload = json.loads(render(ToolResult.success({"rows": "x" * 10_000}), max_chars=100))
        self.assertEqual(len(payload["partial"]), 100)
        self.assertIn("truncated", payload["note"])

    def test_old_tool_results_are_shortened_never_dropped(self):
        read = [transcript.tool_message(f"c{i}", "y" * 2000) for i in range(5)]
        messages = [{"role": "system", "content": "s"}, *read, {"role": "assistant", "content": "ok"}]
        compacted = transcript.compact(messages, keep_recent=2, old_chars=10)
        self.assertEqual(len(compacted), len(messages))
        self.assertTrue(compacted[1]["content"].endswith(transcript.SHORTENED_NOTE))
        self.assertEqual(compacted[5]["content"], "y" * 2000)  # the most recent read results stay whole
        self.assertEqual(messages[1]["content"], "y" * 2000)  # the input is not changed

    def test_results_the_model_has_not_read_yet_are_never_shortened(self):
        # One turn that called 12 tools at once: every result must reach the model whole.
        unread = [transcript.tool_message(f"c{i}", "y" * 2000) for i in range(12)]
        messages = [{"role": "system", "content": "s"}, {"role": "assistant", "content": ""}, *unread]
        compacted = transcript.compact(messages, keep_recent=2, old_chars=10)
        self.assertTrue(all(m["content"] == "y" * 2000 for m in compacted[2:]))

    def test_a_full_month_plan_fits_without_being_cut(self):
        tasks = [
            {"id": i, "title": "Publish an answer-first page on: " + "x" * 80, "status": "planned"}
            for i in range(40)
        ]
        payload = json.loads(render(ToolResult.success({"tasks": tasks})))
        self.assertEqual(len(payload["tasks"]), 40)


class LoopTests(GrowthApiTestCase):
    def setUp(self):
        super().setUp()
        self.program = GrowthProgram.objects.create(
            organization=self.pro_org, created_by_email=PRO_EMAIL, status=GrowthProgram.Status.ACTIVE
        )

    def run_loop(self, model, *, config=None, clock=None):
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}]
        steps = []
        config = config or LoopConfig(policy=policy.ROUTINE, budget=ROOMY, finish_tool=True)
        kwargs = {"clock": clock} if clock else {}
        outcome = drive(self.program, messages, model, config, on_step=steps.append, **kwargs)
        return outcome, steps, messages

    def test_reads_then_finishes_with_a_summary(self):
        model = ScriptedModel(
            [
                scripted_turn(scripted_call("get_plan")),
                scripted_turn(scripted_call(FINISH_TOOL, {"summary": "Nothing to add."})),
            ]
        )
        outcome, steps, _ = self.run_loop(model)
        self.assertEqual((outcome.stop, outcome.text), (StopReason.FINISHED, "Nothing to add."))
        self.assertEqual([s.tool for s in steps], ["get_plan"])
        self.assertTrue(steps[0].ran)

    def test_every_call_gets_exactly_one_result(self):
        model = ScriptedModel(
            [
                scripted_turn(
                    scripted_call("get_plan", call_id="a"),
                    scripted_call(FINISH_TOOL, {"summary": "done"}, call_id="b"),
                    scripted_call("get_overview", call_id="c"),
                )
            ]
        )
        _, steps, messages = self.run_loop(model)
        results = [m["tool_call_id"] for m in messages if m.get("role") == "tool"]
        self.assertEqual(results, ["a", "b", "c"])
        self.assertIn("already finished", messages[-1]["content"])  # after finish: not run
        self.assertEqual([s.tool for s in steps], ["get_plan"])

    def test_refused_tools_are_answered_and_two_in_a_row_stop_the_run(self):
        model = ScriptedModel(
            [scripted_turn(scripted_call("pause_program")), scripted_turn(scripted_call("delete_everything"))]
        )
        outcome, steps, messages = self.run_loop(model)
        self.assertEqual(outcome.stop, StopReason.REFUSALS)
        self.assertEqual([s.ran for s in steps], [False, False])
        self.assertIn("not available", messages[3]["content"])
        self.assertIn("Unknown tool", messages[5]["content"])

    def test_step_budget_stops_the_loop_and_asks_to_wrap_up(self):
        model = ScriptedModel([scripted_turn(scripted_call("get_plan", call_id=f"c{i}")) for i in range(20)])
        budget = Budget(max_steps=3, max_cost_usd=1.0, max_seconds=60)
        outcome, _, messages = self.run_loop(
            model, config=LoopConfig(policy=policy.ROUTINE, budget=budget, wrap_up_at=1)
        )
        self.assertEqual((outcome.stop, outcome.spend.steps), (StopReason.STEPS, 3))
        self.assertEqual(sum(1 for m in messages if m.get("content") == LoopConfig.wrap_up_message), 1)

    def test_cost_budget_stops_the_loop(self):
        model = ScriptedModel([scripted_turn(scripted_call("get_plan"), cost_usd=0.6) for _ in range(5)])
        outcome, _, _ = self.run_loop(model)
        self.assertEqual((outcome.stop, outcome.spend.steps), (StopReason.COST, 2))

    def test_time_budget_stops_the_loop(self):
        ticks = iter([0.0, 0.0, 61.0, 61.0])
        model = ScriptedModel([scripted_turn(scripted_call("get_plan")) for _ in range(5)])
        outcome, _, _ = self.run_loop(model, clock=lambda: next(ticks))
        self.assertEqual(outcome.stop, StopReason.TIME)

    def test_a_model_failure_ends_the_loop(self):
        outcome, _, _ = self.run_loop(ScriptedModel([ModelTurn(ok=False)]))
        self.assertEqual(outcome.stop, StopReason.MODEL_ERROR)

    def test_a_crashing_tool_is_contained(self):
        broken = replace(registry.get("get_plan"), handler=mock.Mock(side_effect=RuntimeError("db")))
        model = ScriptedModel([scripted_turn(scripted_call("get_plan"))], final_text="ok")
        with mock.patch.dict(registry._BY_NAME, {"get_plan": broken}):
            outcome, steps, _ = self.run_loop(model, config=LoopConfig(policy=policy.ROUTINE, budget=ROOMY))
        self.assertEqual(steps[0].result.failure, Failure.CRASHED)
        self.assertEqual((outcome.stop, outcome.text), (StopReason.FINISHED, "ok"))

    def test_the_model_only_sees_tools_its_policy_allows(self):
        model = ScriptedModel([], final_text="ok")
        self.run_loop(model)
        offered = {spec["function"]["name"] for spec in model.requests[0][1]}
        self.assertEqual(offered, {*policy.ROUTINE.allowed_names(), FINISH_TOOL})


class StatTests(SimpleTestCase):
    def test_positioning_headline_prefers_citations_then_answers(self):
        self.assertEqual(
            stats.positioning({"headline": {"citations_analysed": 1240}}), "scanned 1,240 citations"
        )
        self.assertEqual(stats.positioning({"headline": {"answers_analysed": 312}}), "scanned 312 AI answers")
        self.assertEqual(stats.positioning({"available": False}), "")

    def test_the_registry_attaches_a_tools_headline_to_its_result(self):
        tool = replace(
            registry.get("get_positioning"),
            handler=mock.Mock(return_value={"headline": {"citations_analysed": 9}}),
        )
        self.assertEqual(registry.call(None, tool, {}).stat, "scanned 9 citations")
        failing = replace(tool, handler=mock.Mock(return_value={"error": "no report"}))
        self.assertEqual(registry.call(None, failing, {}).stat, "")


class WebSearchTests(SimpleTestCase):
    SERPER = "apps.growth_agent.services.agent.web_tools.serper"

    def test_results_are_trimmed_to_title_link_and_snippet(self):
        from ..services.agent import web_tools

        organic = [
            {"title": f"t{i}", "link": f"https://x.io/{i}", "snippet": "s" * 900, "extra": 1}
            for i in range(12)
        ]
        with mock.patch(self.SERPER) as serper:
            serper.is_configured.return_value = True
            serper.search.return_value = {"organic": organic}
            result = web_tools.search_web(None, {"query": "acme launch"})
        self.assertEqual(len(result.data["results"]), web_tools.MAX_RESULTS)
        self.assertEqual(set(result.data["results"][0]), {"title", "link", "snippet"})
        self.assertEqual(len(result.data["results"][0]["snippet"]), web_tools.MAX_SNIPPET)
        self.assertEqual(result.stat, "searched the web")

    def test_no_key_or_no_answer_is_a_clear_failure(self):
        from ..services.agent import web_tools

        with mock.patch(self.SERPER) as serper:
            serper.is_configured.return_value = False
            self.assertEqual(web_tools.search_web(None, {"query": "x"}).failure, Failure.UNAVAILABLE)
            serper.is_configured.return_value = True
            serper.search.return_value = None
            self.assertEqual(web_tools.search_web(None, {"query": "x"}).failure, Failure.UNAVAILABLE)
        self.assertEqual(web_tools.search_web(None, {}).failure, Failure.INVALID)
