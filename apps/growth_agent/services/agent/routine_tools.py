"""
Routines from the chat: the owner says "do this every Monday" and the agent sets it up.

Chat only (``ToolKind.CONTROL`` is not in any routine's policy), so a routine is only
ever made while the owner is talking to the agent, and a run can never make another.
What a routine may do is fixed in ``runs.routines``: the text here is only *what to
check*; it cannot widen the routine's tools, budget or approvals.
"""

from __future__ import annotations

from ...models import GrowthProgram
from .results import Failure, ToolResult

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

CREATE_DESCRIPTION = (
    "Set up a routine that runs by itself every week, when the owner's own message asks for "
    'something to be done regularly ("every Monday tell me...", "check this each week", "make this '
    "a routine\"). Write the instruction as what to check and report, in the owner's meaning, so it "
    "makes sense without this chat. A routine only reads and reports, unless the owner asks it to "
    "add work to the plan: then set can_plan (it may add up to 5 tasks a run). It can never send, "
    "publish or approve anything. If the owner named no day, ask which day before calling this."
)
CREATE_PARAMETERS = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "A short name, e.g. 'Worst prompts this week'."},
        "instruction": {"type": "string", "description": "What to check and report each week."},
        "weekday": {"type": "string", "enum": list(WEEKDAYS)},
        "can_plan": {"type": "boolean", "description": "True only if the owner asked it to add tasks."},
    },
    "required": ["title", "instruction", "weekday"],
}
LIST_DESCRIPTION = (
    "The routines that run by themselves for this brand: built-in ones and the owner's own, each "
    "with its day, whether it is on, what it does, and its key (needed to delete one)."
)
DELETE_DESCRIPTION = (
    "Delete one of the owner's own routines, by its key from list_routines, when the owner asks to "
    "stop or remove it. Built-in routines cannot be deleted; tell the owner to switch them off in Runs."
)
DELETE_PARAMETERS = {
    "type": "object",
    "properties": {"key": {"type": "string"}},
    "required": ["key"],
}
WHERE = "the Runs page"


def _row(routine, spec) -> dict:
    from ..runs import routines  # noqa: PLC0415  (runs imports the agent's policy)

    return {
        "key": routine.key,
        "title": spec.title,
        "day": WEEKDAYS[routine.weekday % len(WEEKDAYS)],
        "on": routine.enabled,
        "yours": routines.is_custom(routine.key),
        "does": routine.instruction if routines.is_custom(routine.key) else spec.goal.split("\n")[0],
        "may_add_tasks": spec.policy.name == "routine",
    }


def create_routine(program: GrowthProgram, args: dict) -> ToolResult:
    from ..runs import routines  # noqa: PLC0415  (runs imports the agent's policy)

    day = str(args.get("weekday") or "").strip().lower()
    if day not in WEEKDAYS:
        return ToolResult.fail(Failure.INVALID, "weekday must be a day of the week, e.g. monday.")
    new = routines.NewRoutine(
        title=str(args.get("title") or ""),
        instruction=str(args.get("instruction") or ""),
        weekday=WEEKDAYS.index(day),
        can_plan=args.get("can_plan") is True,
        email=program.organization.owner_email,
    )
    try:
        routine = routines.create_custom(program, new)
    except routines.RoutineRejected as exc:
        return ToolResult.fail(Failure.INVALID, str(exc))
    spec = routines.spec_of(routine)
    return ToolResult.success(
        {"created": True, "where": WHERE, **_row(routine, spec)}, stat=f"set up a routine for {day}s"
    )


def list_routines(program: GrowthProgram, _args: dict) -> ToolResult:
    from ..runs import routines  # noqa: PLC0415  (runs imports the agent's policy)

    rows = [(row, routines.spec_of(row)) for row in routines.ensure_routines(program)]
    listed = [_row(row, spec) for row, spec in rows if spec is not None]
    return ToolResult.success({"routines": listed, "where": WHERE})


def delete_routine(program: GrowthProgram, args: dict) -> ToolResult:
    from ..runs import routines  # noqa: PLC0415  (runs imports the agent's policy)

    key = str(args.get("key") or "")
    if not routines.is_custom(key):
        return ToolResult.fail(Failure.INVALID, "Only the owner's own routines can be deleted.")
    if not routines.delete_custom(program, key):
        return ToolResult.fail(Failure.NOT_FOUND, f"No routine has the key {key}.")
    return ToolResult.success({"deleted": True, "key": key})
