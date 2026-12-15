"""
A task's flow for the Calendar: which stage it is at, whether the agent is
working on it right now, and everything that happened to it.

Stages: planned -> drafting -> your approval -> sending -> done. The words
depend on the channel (an email is sent, an article published, a post posted).
``stages_for`` is pure: it reads only the task's status, its draft's state and
two flags, so every path is unit tested. ``flow`` adds the stored history.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.core.cache import cache

from ...models import AgentActionLog, GrowthAction, GrowthTask
from ..control.actions import latest_action
from ..control.timeline import timeline
from ..scheduling.tick import prepare_queued_key

PLANNED, DRAFTING, REVIEW, SENDING, DONE = "planned", "drafting", "review", "sending", "done"
ORDER = (PLANNED, DRAFTING, REVIEW, SENDING, DONE)
MAX_LOG_ENTRIES = 30

# (doing, done) words per channel.
VERBS = {
    "owned_content": ("Publishing", "Published"),
    "satellite_content": ("Publishing", "Published"),
    "owned_social": ("Posting", "Posted"),
}
EMAIL_VERBS = ("Sending", "Sent")

ACTION = GrowthAction.State
TASK = GrowthTask.Status
FAILED_AT_REVIEW = {ACTION.REJECTED, ACTION.EXPIRED, ACTION.REVOKED}
FAILED_AT_SENDING = {ACTION.FAILED, ACTION.NEEDS_RECONCILIATION, ACTION.CANCELLED}


# What the owner can do next. "none" means nothing is needed from them right now.
REVIEW_DRAFT, ADD_CONTACT, CONNECT_TOOL = "review_draft", "add_contact", "connect_tool"
CHECK_OUTCOME, OPEN_DRAFT, RESTORE, SKIP, NONE = "check_outcome", "open_draft", "restore", "skip", "none"
OWNER_FIX = "owner_fix"
STEP_LABELS = {
    REVIEW_DRAFT: "Review and approve the draft",
    ADD_CONTACT: "Add a contact email, or skip",
    CONNECT_TOOL: "Connect the tool it is waiting for",
    CHECK_OUTCOME: "Check whether it went out",
    OPEN_DRAFT: "See what happened to the draft",
    RESTORE: "Restore the task",
    SKIP: "Skip it if you don't want it",
    NONE: "Nothing needed from you",
    OWNER_FIX: "Fix it, then mark it done",
}
OWNER_CHANNEL = "owner_todo"
OWNER_ORDER = (PLANNED, REVIEW, DONE)
OWNER_LABELS = {PLANNED: "Found by the agent", REVIEW: "Your fix", DONE: "Verified fixed"}


@dataclass(frozen=True)
class Position:
    stage: str
    state: str  # "current" | "failed" | "complete"
    note: str
    step: str = NONE  # the owner's next step, a key of STEP_LABELS


def _labels(channel: str) -> dict[str, str]:
    doing, done = VERBS.get(channel, EMAIL_VERBS)
    return {
        PLANNED: "Planned",
        DRAFTING: "Writing the draft",
        REVIEW: "Your approval",
        SENDING: doing,
        DONE: done,
    }


def _from_action(action_state: str, channel: str) -> Position | None:
    doing, done = VERBS.get(channel, EMAIL_VERBS)
    if action_state == ACTION.SUCCEEDED:
        return Position(DONE, "complete", f"{done}.")
    if action_state == ACTION.DISPATCHING:
        return Position(SENDING, "current", f"{doing} now.")
    if action_state == ACTION.APPROVED:
        return Position(SENDING, "current", f"Approved. {doing} on its day.")
    if action_state == ACTION.AWAITING_APPROVAL:
        return Position(REVIEW, "current", "The draft is ready. Waiting for your approval.", REVIEW_DRAFT)
    if action_state in FAILED_AT_REVIEW:
        note = f"The draft was {action_state.replace('_', ' ')}. Nothing was sent."
        return Position(REVIEW, "failed", note, OPEN_DRAFT)
    if action_state in FAILED_AT_SENDING:
        step = OPEN_DRAFT if action_state == ACTION.FAILED else CHECK_OUTCOME
        return Position(SENDING, "failed", "It didn't go through. Check the draft in Approvals.", step)
    return None


def _from_task(task_status: str, payload: dict, queued: bool) -> Position:
    if task_status == TASK.DONE:
        return Position(DONE, "complete", "Done.")
    if task_status == TASK.SKIPPED:
        return Position(PLANNED, "failed", str(payload.get("skipped") or "Skipped."), RESTORE)
    if task_status == TASK.FAILED:
        return Position(DRAFTING, "failed", str(payload.get("error") or "The draft couldn't be written."))
    if payload.get("needs_contact"):
        return Position(
            REVIEW, "current", "No contact email was found. Add one or skip the task.", ADD_CONTACT
        )
    if task_status in (TASK.EXECUTING, TASK.READY):
        return Position(DRAFTING, "current", "The agent is writing the draft.")
    if payload.get("waiting_for"):
        return Position(DRAFTING, "current", f"Waiting: {payload['waiting_for']}", CONNECT_TOOL)
    if queued:
        return Position(DRAFTING, "current", "The agent is writing the draft.")
    return Position(PLANNED, "current", "Scheduled. The agent drafts it ahead of its day.", SKIP)


def _owner_position(task_status: str, payload: dict) -> Position:
    """A to-do only the owner can do: found -> their fix -> verified by the agent's next check."""
    if task_status == TASK.DONE:
        verified = payload.get("verified_fixed_on")
        note = (
            f"The agent checked again on {verified} and the problem is gone." if verified else "Marked done."
        )
        return Position(DONE, "complete", note)
    if task_status == TASK.SKIPPED:
        return Position(PLANNED, "failed", "Dismissed. It won't be raised again for two weeks.", RESTORE)
    how = str((payload.get("finding") or {}).get("how") or "Fix it on your site.")
    return Position(REVIEW, "current", how, OWNER_FIX)


def position(task_status: str, action_state: str, payload: dict, *, channel: str, queued: bool) -> Position:
    if channel == OWNER_CHANNEL:
        return _owner_position(task_status, payload)
    return _from_action(action_state, channel) or _from_task(task_status, payload, queued)


def is_working(task_status: str, action_state: str, queued: bool, *, waiting: bool = False) -> bool:
    """True while the agent is busy on it: drafting (or queued to draft) or sending.
    A task waiting for a tool is re-checked hourly, which queues it briefly; that is not work."""
    queued_to_draft = task_status == TASK.PLANNED and queued and not waiting
    drafting = task_status == TASK.EXECUTING or queued_to_draft
    return drafting or action_state == ACTION.DISPATCHING


def stages_for(pos: Position, channel: str) -> list[dict]:
    owner = channel == OWNER_CHANNEL
    labels = OWNER_LABELS if owner else _labels(channel)
    order = OWNER_ORDER if owner else ORDER
    at = order.index(pos.stage)
    stages = []
    for index, key in enumerate(order):
        if index < at or pos.state == "complete":
            state = "done"
        elif index == at:
            state = "failed" if pos.state == "failed" else "current"
        else:
            state = "upcoming"
        stages.append({"key": key, "label": labels[key], "state": state})
    return stages


def queued_ids(task_ids: list[int]) -> set[int]:
    """Tasks waiting on the queue to be drafted, in one cache round trip."""
    keys = {prepare_queued_key(task_id): task_id for task_id in task_ids}
    return {keys[key] for key in cache.get_many(list(keys))}


def _log(task: GrowthTask) -> list[AgentActionLog]:
    return list(task.action_logs.select_related("task").order_by("-created_at")[:MAX_LOG_ENTRIES])


def _waiting(task: GrowthTask) -> bool:
    return bool((task.result_payload or {}).get("waiting_for"))


def flow(task: GrowthTask) -> dict:
    action = latest_action(task)
    action_state = action.state if action else ""
    queued = task.id in queued_ids([task.id])
    pos = position(task.status, action_state, task.result_payload or {}, channel=task.channel, queued=queued)
    return {
        "working": is_working(task.status, action_state, queued, waiting=_waiting(task)),
        "stage": pos.stage,
        "note": pos.note,
        "next_step": {"key": pos.step, "label": STEP_LABELS[pos.step]},
        "stages": stages_for(pos, task.channel),
        # For the owner's to-dos: the pages or crawlers the finding covers.
        "items": list(((task.result_payload or {}).get("finding") or {}).get("items") or []),
        "action": {
            "id": action.public_id,
            "kind": action.kind,
            "state": action.state,
            "timeline": timeline(action),
        }
        if action
        else None,
        "log": _log(task),
    }
