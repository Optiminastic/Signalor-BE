"""
Planning tools: the agent adds new work to the month plan (the Calendar).

Adding a task changes nothing outside Signalor. The task is drafted later by its
channel and nothing is sent or published until the owner approves that exact
draft (Phase 1). Every rule here is checked in code; the model only proposes.
"""

from __future__ import annotations

from datetime import date

from django.db import transaction
from django.utils import timezone

from ...models import AgentActionLog, GrowthCycle, GrowthProgram, GrowthTask
from ..planning.plan import active_cycle, runnable_channels
from ..planning.schedule import DAYS_PER_WEEK, SATELLITE_TACTIC, TASKS_PER_WEEK, WEEKS_PER_CYCLE
from ..planning.tactics import TACTICS
from .results import Failure, ToolResult

TASK_ADDED = "agent_task_added"
MAX_TITLE = 300
MAX_TARGET = 500
MAX_RATIONALE = 1000
MAX_PROMPTS = 5
SATURDAY = 5
# Created on their own cadence by other parts of the agent, never by hand.
AUTOMATIC_TACTICS = frozenset({SATELLITE_TACTIC, "satellite_refresh", "social_post"})
# A task in one of these states still counts as planned or done work.
OPEN_OR_DONE = (
    GrowthTask.Status.PLANNED,
    GrowthTask.Status.READY,
    GrowthTask.Status.AWAITING_APPROVAL,
    GrowthTask.Status.EXECUTING,
    GrowthTask.Status.DONE,
)


def plannable_tactics() -> list[str]:
    runnable = runnable_channels()
    return sorted(key for key, t in TACTICS.items() if t.channel in runnable and key not in AUTOMATIC_TACTICS)


ADD_TASK_DESCRIPTION = (
    "Add one new task to this month's plan (the Calendar). Use it only for work backed by evidence you "
    "read with another tool (a lost prompt, a citation gap, a falling keyword). Nothing is sent: the task "
    "is drafted later and the owner approves every draft. Refused if the same tactic and target is "
    "already planned or done, if the date is outside the plan or on a weekend, or if that week is full."
)
ADD_TASK_PARAMETERS = {
    "type": "object",
    "properties": {
        "tactic": {"type": "string", "enum": plannable_tactics()},
        "title": {
            "type": "string",
            "description": "Short and specific, e.g. 'Comparison page: Signalor vs Acme'.",
        },
        "target": {"type": "string", "description": "The site, topic or prompt the task is about."},
        "target_url": {"type": "string", "description": "Optional page the task is aimed at (https)."},
        "scheduled_for": {"type": "string", "description": "A weekday inside the plan, YYYY-MM-DD."},
        "rationale": {
            "type": "string",
            "description": "The evidence: what you read that calls for this task.",
        },
        "prompts": {"type": "array", "items": {"type": "string"}, "description": "AI prompts it should win."},
    },
    "required": ["tactic", "title", "target", "scheduled_for", "rationale"],
}


def _text(args: dict, key: str, limit: int) -> str:
    value = args.get(key)
    return value.strip()[:limit] if isinstance(value, str) else ""


def _parse_day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _date_problem(cycle: GrowthCycle, day: date | None, today: date) -> ToolResult | None:
    plan_range = f"{cycle.starts_on.isoformat()} to {cycle.ends_on.isoformat()}"
    if day is None:
        return ToolResult.fail(Failure.INVALID, "scheduled_for must be a date, YYYY-MM-DD.")
    if not cycle.starts_on <= day <= cycle.ends_on:
        return ToolResult.fail(Failure.INVALID, "That date is outside the plan.", f"Use {plan_range}.")
    if day < today:
        return ToolResult.fail(
            Failure.INVALID, "That date is in the past.", f"Use today or later, up to {cycle.ends_on}."
        )
    if day.weekday() >= SATURDAY:
        return ToolResult.fail(Failure.INVALID, "Tasks go on weekdays only.", "Pick a Monday to Friday.")
    return None


def week_of(cycle: GrowthCycle, day: date) -> int:
    return min(WEEKS_PER_CYCLE, (day - cycle.starts_on).days // DAYS_PER_WEEK + 1)


def _weeks_with_room(cycle: GrowthCycle) -> list[int]:
    return [w for w in range(1, WEEKS_PER_CYCLE + 1) if _week_load(cycle, w) < TASKS_PER_WEEK]


def _week_load(cycle: GrowthCycle, week: int) -> int:
    return (
        cycle.tasks.filter(week=week)
        .exclude(status=GrowthTask.Status.SKIPPED)
        .exclude(tactic__in=AUTOMATIC_TACTICS)
        .count()
    )


def _duplicate(program: GrowthProgram, tactic: str, target: str) -> bool:
    return GrowthTask.objects.filter(
        cycle__program=program, tactic=tactic, target__iexact=target, status__in=OPEN_OR_DONE
    ).exists()


def _input_problem(args: dict) -> ToolResult | None:
    tactic = args.get("tactic")
    if tactic not in plannable_tactics():
        return ToolResult.fail(
            Failure.INVALID, f"Unknown tactic {tactic}.", f"Use one of: {', '.join(plannable_tactics())}."
        )
    if not _text(args, "title", MAX_TITLE) or not _text(args, "target", MAX_TARGET):
        return ToolResult.fail(Failure.INVALID, "title and target are required.")
    if not _text(args, "rationale", MAX_RATIONALE):
        return ToolResult.fail(
            Failure.INVALID, "rationale is required: say what evidence calls for this task."
        )
    url = _text(args, "target_url", 2048)
    if url and not url.startswith("https://"):
        return ToolResult.fail(Failure.INVALID, "target_url must start with https://.")
    return None


def _row(cycle: GrowthCycle, args: dict, day: date) -> GrowthTask:
    tactic = TACTICS[args["tactic"]]
    prompts = [p.strip()[:MAX_TARGET] for p in args.get("prompts") or [] if isinstance(p, str) and p.strip()]
    return GrowthTask(
        cycle=cycle,
        week=week_of(cycle, day),
        scheduled_for=day,
        channel=tactic.channel,
        tactic=tactic.key,
        title=_text(args, "title", MAX_TITLE),
        rationale=_text(args, "rationale", MAX_RATIONALE),
        target=_text(args, "target", MAX_TARGET),
        target_url=_text(args, "target_url", 2048),
        prompts=prompts[:MAX_PROMPTS],
        effort=tactic.effort,
    )


def _checked(program: GrowthProgram, args: dict, today: date) -> tuple[GrowthCycle, date] | ToolResult:
    cycle = active_cycle(program)
    if cycle is None:
        return ToolResult.fail(Failure.UNAVAILABLE, "No month plan is open right now.", "Do not add tasks.")
    problem = _input_problem(args)
    if problem:
        return problem
    day = _parse_day(args.get("scheduled_for"))
    problem = _date_problem(cycle, day, today)
    if problem is not None or day is None:
        return problem or ToolResult.fail(Failure.INVALID, "scheduled_for must be a date, YYYY-MM-DD.")
    if _duplicate(program, args["tactic"], _text(args, "target", MAX_TARGET)):
        return ToolResult.fail(Failure.LIMIT, "That tactic and target is already planned or done.")
    if _week_load(cycle, week_of(cycle, day)) >= TASKS_PER_WEEK:
        room = ", ".join(str(w) for w in _weeks_with_room(cycle)) or "none"
        return ToolResult.fail(Failure.LIMIT, "That week is full.", f"Weeks with room: {room}.")
    return cycle, day


def add_calendar_task(program: GrowthProgram, args: dict, today: date | None = None) -> ToolResult:
    from ..execution import audit  # noqa: PLC0415  (audit imports the models layer)

    checked = _checked(program, args, today or timezone.now().date())
    if isinstance(checked, ToolResult):
        return checked
    cycle, day = checked
    with transaction.atomic():
        task = _row(cycle, args, day)
        task.save()
        audit.record(program, task, TASK_ADDED, AgentActionLog.Outcome.SUCCEEDED, {"date": day.isoformat()})
    data = {
        "added": {"id": task.id, "title": task.title, "scheduled_for": day.isoformat(), "week": task.week}
    }
    return ToolResult.success(data, changed=[task.id])


def tasks_exist(program: GrowthProgram, task_ids: list[int]) -> bool:
    """Verification: every task a run says it added is in this brand's open plan."""
    if not task_ids:
        return True
    found = GrowthTask.objects.filter(
        pk__in=task_ids, cycle__program=program, cycle__status=GrowthCycle.Status.ACTIVE
    ).count()
    return found == len(set(task_ids))
