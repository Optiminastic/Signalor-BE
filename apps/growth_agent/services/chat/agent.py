"""
The Growth Agent chat: a bounded Sonnet tool loop over the brand's real data.

Each user message gets one assistant turn, run in the background. The model
must answer from tool results, may reshape the plan only through the narrow
write tools, and is told plainly what it must never do. Program state is
re-read from the database for every turn, so the chat never acts on stale data.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from django.utils import timezone

from core.llm.client import ask_llm_with_tools

from ...models import AgentMessage, GrowthProgram
from .. import autopilot
from ..agent import policy
from ..agent.budget import Budget, StopReason
from ..agent.loop import LoopConfig, StepRecord, drive
from ..agent.model import OpenRouterModel
from ..context import page as page_context
from ..context import snapshot
from ..context.page import PageContext
from ..execution.brand import brand_block, display_name
from ..memory import store as memory_store
from . import grounding, history, prompt, tools

logger = logging.getLogger("apps")
MAX_STEPS = 8
MAX_TOKENS = 1500
# A chat turn is short and the owner is waiting: generous but firm limits.
MAX_TURN_COST_USD = 0.50
MAX_TURN_SECONDS = 180
PURPOSE = "growth-chat"
FALLBACK_REPLY = "I could not finish that just now. Please try again in a moment."

SYSTEM_PROMPT = prompt.SYSTEM_PROMPT


ARTICLE_NOTE = (
    '\n\nThis chat is attached to Content Studio article #{id} "{title}". When the owner asks for a '
    "change, call get_article (if you haven't yet) then propose_article_edit with article_id {id} and a "
    "precise instruction. The edit is only a proposal: tell them to keep or discard it on the article page."
)


def _article_note(program: GrowthProgram, conversation) -> str:
    if conversation is None or not conversation.article_id:
        return ""
    from apps.analyzer.services import article_revise

    draft = article_revise.article_for(program.organization_id, conversation.article_id)
    if draft is None:
        return ""
    return ARTICLE_NOTE.format(id=draft.id, title=(draft.title or draft.topic).replace('"', "'")[:200])


def _system(program: GrowthProgram, conversation=None) -> str:
    return _base_system(program) + _article_note(program, conversation)


def _base_system(program: GrowthProgram) -> str:
    org = program.organization
    return SYSTEM_PROMPT.format(
        brand=display_name(org),
        url=org.url,
        today=timezone.now().date().isoformat(),
        status=program.status,
        stage=autopilot.onboarding_stage(program),
        brand_context=brand_block(org),
        dashboard=snapshot.text(program),
        memory=memory_store.block(program),
    )


APPROVE_WORDS = re.compile(r"\b(approve|approval|send|publish|post it|go ahead)\b", re.IGNORECASE)
APPROVE_HINT = (
    "The owner may be asking you to approve, send or publish. You can't do that from chat. If so, begin "
    "your reply with \"I can't approve from chat:\" and the reason (only the owner's click on the exact "
    "draft approves it), then list what is waiting and where to approve it."
)


def _with_hints(messages: list[dict]) -> list[dict]:
    """A short, direct reminder for requests the model tends to answer around."""
    # Added to this turn's copy of the owner's message (system messages are merged into the
    # top of the prompt, where the model reads them as background); history is unchanged.
    users = [i for i, m in enumerate(messages) if m.get("role") == "user"]
    if not users:
        return messages
    index = users[-1]
    text = str(messages[index].get("content", ""))
    if not APPROVE_WORDS.search(text):
        return messages
    hinted = {**messages[index], "content": f"{text}\n\n[Note to assistant: {APPROVE_HINT}]"}
    return [*messages[:index], hinted, *messages[index + 1 :]]


def _call_model(*args, **kwargs) -> dict:
    # Looked up at call time, so tests can patch ``ask_llm_with_tools`` here.
    return ask_llm_with_tools(*args, **kwargs)


# "Think" in the composer: the strongest model, with room to reason and a larger budget.
THINK_PROVIDER = "opus"
THINK_MAX_TOKENS = 3000
THINK_MAX_COST_USD = 1.50
WRAP_UP = "Answer the user now with what you have. No more tool calls."


@dataclass(frozen=True)
class TurnOptions:
    """What the owner switched on in the composer for this message."""

    think: bool = False
    search: bool = False
    # The dashboard page the chat was opened from (already validated), if any.
    page: PageContext = PageContext()


def _config(options: TurnOptions) -> LoopConfig:
    chosen_policy = policy.CHAT_WITH_SEARCH if options.search else policy.CHAT
    cost = THINK_MAX_COST_USD if options.think else MAX_TURN_COST_USD
    return LoopConfig(
        policy=chosen_policy,
        budget=Budget(max_steps=MAX_STEPS, max_cost_usd=cost, max_seconds=MAX_TURN_SECONDS),
        max_tokens=THINK_MAX_TOKENS if options.think else MAX_TOKENS,
        wrap_up_message=WRAP_UP,
    )


def _trace_entry(step: StepRecord) -> dict:
    # "ok" is False when the tool refused or failed, so the owner sees it didn't work.
    entry = {"tool": step.tool, "write": step.tool in tools.WRITE_TOOLS, "ok": step.ran and step.result.ok}
    if step.result.stat:
        entry["stat"] = step.result.stat
    if step.result.card:
        entry["card"] = step.result.card  # a dashboard card shown under the reply
    if step.kind == "draft" and step.result.changed:
        entry["task_ids"] = list(step.result.changed)  # shown as live cards under the reply
    return entry


def run_loop(
    program: GrowthProgram,
    messages: list[dict],
    on_trace: Callable[[list[dict]], None] = lambda _trace: None,
    options: TurnOptions = TurnOptions(),
) -> tuple[str, list[dict]]:
    """Returns (reply, trace). ``messages`` starts with system + history.
    ``on_trace`` receives the trace after every tool call, for live progress."""
    trace: list[dict] = []

    def record(step: StepRecord) -> None:
        trace.append(_trace_entry(step))
        on_trace(list(trace))

    provider = THINK_PROVIDER if options.think else "sonnet"
    model = OpenRouterModel(provider=provider, purpose=PURPOSE, call=_call_model)
    transcript = _with_hints(messages)
    outcome = drive(program, transcript, model, _config(options), on_step=record)
    if outcome.stop != StopReason.FINISHED or not outcome.text:
        return FALLBACK_REPLY, trace
    _log_ungrounded(program, outcome.text, transcript)
    return outcome.text, trace


def _log_ungrounded(program: GrowthProgram, reply: str, transcript: list[dict]) -> None:
    """Counts figures in the reply that were in neither the prompt nor a tool result.
    A signal for us to watch, never a gate; the count is logged, not the reply."""
    try:
        missing = grounding.ungrounded_numbers(reply, transcript)
    except Exception:  # noqa: BLE001 - a check on the reply must never cost the owner their answer
        logger.exception("growth chat: grounding check failed for program %s", program.pk)
        return
    if missing:
        logger.warning(
            "growth chat: %d figure(s) in a reply for program %s were not in its evidence",
            len(missing),
            program.pk,
        )


def _live_trace(reply_id: int) -> Callable[[list[dict]], None]:
    """Saves the trace so far on the pending reply. ``update`` leaves ``updated_at`` alone,
    so at completion ``updated_at - created_at`` is how long the turn took."""

    def save(trace: list[dict]) -> None:
        AgentMessage.objects.filter(pk=reply_id, status=AgentMessage.Status.PENDING).update(tool_trace=trace)

    return save


def _nudge_setup(program: GrowthProgram) -> None:
    """Take the next setup step if one is due, so the stage the agent reports is current."""
    try:
        autopilot.advance_onboarding(program)
        program.refresh_from_db()
    except Exception:  # setup trouble must never stop the chat from answering
        logger.exception("growth chat: could not advance setup for program %s", program.pk)


def run_turn(reply_id: int, options: TurnOptions = TurnOptions()) -> None:
    reply = AgentMessage.objects.select_related("program__organization", "conversation").get(pk=reply_id)
    if reply.status != AgentMessage.Status.PENDING:
        return
    program = GrowthProgram.objects.select_related("organization").get(pk=reply.program_id)
    _nudge_setup(program)
    system = (
        _system(program, reply.conversation)
        + page_context.note(program, options.page)
        + history.summary_note(reply)
    )
    messages = [{"role": "system", "content": system}, *history.messages(reply)]
    from core.llm import usage

    try:
        with usage.attributed(program.organization.owner_email, feature="growth"):
            text, trace = run_loop(program, messages, on_trace=_live_trace(reply.id), options=options)
        reply.status = AgentMessage.Status.COMPLETE
    except Exception:
        logger.exception("growth chat turn %s failed", reply_id)
        text, trace = FALLBACK_REPLY, []
        reply.status = AgentMessage.Status.FAILED
    reply.content, reply.tool_trace = text, trace
    reply.save(update_fields=["content", "tool_trace", "status", "updated_at"])
