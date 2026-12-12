"""
The one agent loop, shared by the chat and by scheduled runs.

Each turn: check the budget, ask the model, then for every tool call decide in
code (``policy``) whether it may run, run it (``registry``) and append exactly
one result. The loop owns no persistence: ``on_step`` receives every call as it
happens, so the chat builds its trace and a run stores its steps.

Guarantees:
- every tool call gets exactly one result message, refusals included;
- a refused or failed call is told why, with a hint, and never retried here;
- the loop stops on an answer, ``finish``, a budget limit, a model failure, or
  ``MAX_REFUSALS`` refused calls in a row;
- the transcript sent to the model is bounded (``transcript.compact``).
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from ...models import GrowthProgram
from . import registry, transcript
from .budget import Budget, Spend, StopReason, exceeded, steps_left
from .model import ModelClient, ModelTurn, ToolCall
from .policy import Policy, decide
from .results import Failure, ToolResult, render

MAX_REFUSALS = 2
DEFAULT_MAX_TOKENS = 1500
FINISH_TOOL = "finish"
FINISH_SPEC = {
    "type": "function",
    "function": {
        "name": FINISH_TOOL,
        "description": "Call once when the work is done. Summarise what you found and what you changed, "
        "in two or three plain sentences for the owner.",
        "parameters": {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        },
    },
}
NOT_RUN = ToolResult.fail(Failure.NOT_ALLOWED, "Not run: the work already finished.")


@dataclass(frozen=True)
class LoopConfig:
    policy: Policy
    budget: Budget
    max_tokens: int = DEFAULT_MAX_TOKENS
    # Runs end by calling ``finish``; the chat ends by answering in plain text.
    finish_tool: bool = False
    # Sent once when this many turns are left, so the model wraps up in time.
    wrap_up_at: int = 2
    wrap_up_message: str = "Finish now with what you have. No more tool calls."


@dataclass(frozen=True)
class StepRecord:
    index: int
    tool: str
    kind: str  # "" for unknown tools
    arguments: dict
    result: ToolResult
    ran: bool  # False when policy refused it
    duration_ms: int


@dataclass
class LoopOutcome:
    stop: StopReason
    text: str
    spend: Spend
    changed: list[int] = field(default_factory=list)  # ids written by plan tools

    @property
    def succeeded(self) -> bool:
        return self.stop == StopReason.FINISHED


@dataclass
class _State:
    program: GrowthProgram
    config: LoopConfig
    messages: list[dict]
    on_step: Callable[[StepRecord], None]
    spend: Spend
    calls: Counter = field(default_factory=Counter)
    refusals_in_row: int = 0
    step_index: int = 0
    changed: list[int] = field(default_factory=list)
    finished_summary: str | None = None
    wrapped_up: bool = False


def _execute(state: _State, call: ToolCall) -> tuple[ToolResult, str, bool]:
    """(result, kind, ran) for one call, after the policy decides."""
    decision = decide(state.config.policy, call.name, state.calls)
    kind = str(decision.tool.kind) if decision.tool else ""
    if decision.refusal is not None or decision.tool is None:
        return decision.refusal or registry.unknown(call.name, ()), kind, False
    return registry.call(state.program, decision.tool, call.arguments), kind, True


def _run_call(state: _State, call: ToolCall) -> ToolResult:
    started = time.monotonic()
    result, kind, ran = _execute(state, call)
    if ran:
        state.calls[call.name] += 1
        state.changed.extend(result.changed)
    state.refusals_in_row = 0 if ran else state.refusals_in_row + 1
    duration_ms = int((time.monotonic() - started) * 1000)
    state.on_step(StepRecord(state.step_index, call.name, kind, call.arguments, result, ran, duration_ms))
    state.step_index += 1
    return result


def _answer_calls(state: _State, turn: ModelTurn) -> None:
    """Appends one result per call, in order. After ``finish``, the rest are marked not run."""
    for call in turn.tool_calls:
        if state.finished_summary is not None:
            result = NOT_RUN
        elif call.name == FINISH_TOOL and state.config.finish_tool:
            state.finished_summary = str(call.arguments.get("summary", "")).strip()
            result = ToolResult.success({"finished": True})
        else:
            result = _run_call(state, call)
        state.messages.append(transcript.tool_message(call.id, render(result)))


def _tools(config: LoopConfig) -> list[dict]:
    specs = registry.specs(config.policy.allowed_names())
    return [*specs, FINISH_SPEC] if config.finish_tool else specs


def _maybe_wrap_up(state: _State) -> None:
    if not state.wrapped_up and steps_left(state.config.budget, state.spend) <= state.config.wrap_up_at:
        state.messages.append({"role": "user", "content": state.config.wrap_up_message})
        state.wrapped_up = True


def _outcome(state: _State, stop: StopReason, text: str = "") -> LoopOutcome:
    return LoopOutcome(stop, text, state.spend, list(state.changed))


def _turn(state: _State, model: ModelClient, tools: list[dict]) -> LoopOutcome | None:
    """One model turn. Returns the outcome when the loop must stop."""
    turn = model.complete(transcript.compact(state.messages), tools, max_tokens=state.config.max_tokens)
    if not turn.ok:
        return _outcome(state, StopReason.MODEL_ERROR)
    state.spend.add(
        cost_usd=turn.cost_usd, prompt_tokens=turn.prompt_tokens, completion_tokens=turn.completion_tokens
    )
    if not turn.tool_calls:
        return _outcome(state, StopReason.FINISHED, turn.text.strip())
    state.messages.append(turn.message)
    _answer_calls(state, turn)
    if state.finished_summary is not None:
        return _outcome(state, StopReason.FINISHED, state.finished_summary)
    if state.refusals_in_row >= MAX_REFUSALS:
        return _outcome(state, StopReason.REFUSALS)
    return None


def drive(
    program: GrowthProgram,
    messages: list[dict],
    model: ModelClient,
    config: LoopConfig,
    *,
    on_step: Callable[[StepRecord], None] = lambda _record: None,
    clock: Callable[[], float] = time.monotonic,
) -> LoopOutcome:
    """Runs the loop until it stops. ``messages`` (system prompt first) is extended in place."""
    state = _State(program, config, messages, on_step, Spend(started_at=clock()))
    tools = _tools(config)
    while True:
        limit = exceeded(config.budget, state.spend, clock())
        if limit is not None:
            return _outcome(state, limit)
        _maybe_wrap_up(state)
        outcome = _turn(state, model, tools)
        if outcome is not None:
            return outcome
