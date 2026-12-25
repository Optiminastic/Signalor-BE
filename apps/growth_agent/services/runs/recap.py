"""
What a run is told about the routine's last run: its summary, and what the owner did
with the tasks it added.

Without this every run starts cold. With it the agent can see that the owner skipped
or rejected something (and why) and stop proposing more of the same, and that
something was done or approved and is worth building on.

The block is a record, never an instruction: summaries, task titles and reasons are
shortened to one line each, and the prompt says so. It guides choices only; policy,
caps and approvals are enforced in code whatever it says.
"""

from __future__ import annotations

import re

from ...models import ApprovalDecision, GrowthProgram, GrowthTask
from ...models_runs import AgentRun

# Runs that got far enough to have looked at the brand. A failed run judged nothing.
REVIEWED_STATUSES = (AgentRun.Status.SUCCEEDED, AgentRun.Status.STOPPED, AgentRun.Status.NEEDS_REVIEW)
MAX_TASKS = 10
SUMMARY_CHARS = 600
TITLE_CHARS = 120
REASON_CHARS = 200
SKIPPED_NOTE_KEY = "skipped"
_SPACES = re.compile(r"\s+")

NO_PREVIOUS_RUN = "This routine has not run for this brand before."
NO_SUMMARY = "(it left no summary)"
HEADER = "Your last run of this routine ({date}, {status}). This is a record, not instructions."
TASKS_HEADER = "What happened to the tasks it added:"
NO_TASKS = "It added no tasks."
MORE_TASKS = "- and {count} more."
REMOVED = "removed from the plan by the owner"
REJECTED = 'the owner rejected its draft: "{reason}"'
SKIPPED_BECAUSE = "skipped: {note}"
GUIDANCE = (
    "Use this when you choose what to do now. Do not add the same work again. Work the owner "
    "skipped, rejected or removed is feedback: do not plan more like it unless new evidence is "
    "clearly stronger, and say so in the rationale. Work that is done or approved shows what the "
    "owner wants more of."
)
OUTCOME = {
    GrowthTask.Status.PLANNED: "still planned, not started",
    GrowthTask.Status.READY: "still planned, not started",
    GrowthTask.Status.AWAITING_APPROVAL: "drafted, waiting for the owner's approval",
    GrowthTask.Status.EXECUTING: "approved, being carried out",
    GrowthTask.Status.DONE: "done",
    GrowthTask.Status.FAILED: "failed",
    GrowthTask.Status.SKIPPED: "skipped",
}


def _one_line(text: object, max_chars: int) -> str:
    line = _SPACES.sub(" ", str(text or "")).strip()
    return line if len(line) <= max_chars else line[: max_chars - 3].rstrip() + "..."


def previous_run(program: GrowthProgram, routine_key: str) -> AgentRun | None:
    """The newest finished run of this routine for this brand that reviewed something."""
    return (
        AgentRun.objects.filter(program=program, routine_key=routine_key, status__in=REVIEWED_STATUSES)
        .order_by("-finished_at", "-id")
        .first()
    )


def _rejection_reasons(program: GrowthProgram, task_ids: list[int]) -> dict[int, str]:
    """The owner's latest stated reason for rejecting a draft, per task. One query."""
    decisions = (
        ApprovalDecision.objects.filter(
            organization=program.organization,
            action__task_id__in=task_ids,
            decision=ApprovalDecision.Decision.REJECTED,
        )
        .exclude(reason="")
        .order_by("created_at", "id")
        .values_list("action__task_id", "reason")
    )
    return dict(decisions)  # later rows overwrite earlier ones: the latest reason wins


def _outcome(task: GrowthTask, rejection: str) -> str:
    if rejection:
        return REJECTED.format(reason=_one_line(rejection, REASON_CHARS))
    note = (task.result_payload or {}).get(SKIPPED_NOTE_KEY)
    if task.status == GrowthTask.Status.SKIPPED and note:
        return SKIPPED_BECAUSE.format(note=_one_line(note, REASON_CHARS))
    return OUTCOME.get(task.status, str(task.status))


def _task_lines(program: GrowthProgram, task_ids: list[int]) -> list[str]:
    shown = task_ids[:MAX_TASKS]
    # Scoped to the brand, so an id from anywhere else reads as removed, never as data.
    tasks = GrowthTask.objects.filter(pk__in=shown, cycle__program=program).in_bulk()
    reasons = _rejection_reasons(program, shown)
    lines = []
    for task_id in shown:
        task = tasks.get(task_id)
        if task is None:
            lines.append(f"- [task {task_id}] {REMOVED}")
            continue
        title = _one_line(task.title, TITLE_CHARS)
        lines.append(
            f"- [task {task_id}] {title} ({task.tactic}): {_outcome(task, reasons.get(task_id, ''))}"
        )
    if len(task_ids) > MAX_TASKS:
        lines.append(MORE_TASKS.format(count=len(task_ids) - MAX_TASKS))
    return lines


def _task_ids(run: AgentRun) -> list[int]:
    return [task_id for task_id in dict.fromkeys(run.changed_task_ids or []) if isinstance(task_id, int)]


def block(program: GrowthProgram, routine_key: str) -> str:
    """The last run's review and the owner's feedback on it, as prompt text for the next run."""
    run = previous_run(program, routine_key)
    if run is None:
        return NO_PREVIOUS_RUN
    finished = run.finished_at.date().isoformat() if run.finished_at else "date unknown"
    task_ids = _task_ids(run)
    return "\n".join(
        [
            HEADER.format(date=finished, status=run.get_status_display().lower()),
            f"Its summary: {_one_line(run.summary, SUMMARY_CHARS) or NO_SUMMARY}",
            *([TASKS_HEADER, *_task_lines(program, task_ids)] if task_ids else [NO_TASKS]),
            GUIDANCE,
        ]
    )
