"""
Queues agent runs: due routines from the brand tick, and manual starts from the owner.

Idempotent by construction: a run's ``idempotency_key`` is unique, so the same
routine on the same day (``routine:<id>:<date>``) is one run however often the
tick asks, and two clicks in the same minute start one manual run.
"""

from __future__ import annotations

from datetime import date, datetime

from django.conf import settings

from ...models import GrowthProgram
from ...models_runs import AgentRoutine, AgentRun
from ..planning.plan import active_cycle
from .routines import RoutineSpec, ensure_routines, spec_of

ACTIVE_STATUSES = (AgentRun.Status.QUEUED, AgentRun.Status.RUNNING)


class RunError(Exception):
    """A run can't be started; the message is safe to show the owner."""


def dispatch_run(run_id: int) -> None:
    """Hands a queued run to the background queue (inline thread without a broker)."""
    from ...analysis_tasks import dispatch_agent_run  # noqa: PLC0415  (avoids an import cycle)

    dispatch_agent_run(run_id)


def _create(
    program: GrowthProgram,
    routine: AgentRoutine,
    spec: RoutineSpec,
    *,
    key: str,
    trigger: str,
    email: str = "",
) -> tuple[AgentRun, bool]:
    return AgentRun.objects.get_or_create(
        idempotency_key=key,
        defaults={
            "program": program,
            "routine": routine,
            "routine_key": spec.key,
            "trigger": trigger,
            "requested_by_email": email,
            "max_steps": spec.budget.max_steps,
            "max_cost_usd": spec.budget.max_cost_usd,
            "max_seconds": int(spec.budget.max_seconds),
        },
    )


def _due(routine: AgentRoutine, today: date) -> bool:
    return routine.enabled and routine.weekday == today.weekday() and routine.last_run_on != today


def enqueue_due(program: GrowthProgram, today: date) -> list[AgentRun]:
    """Queues this brand's routines that are due today. Returns the runs it created."""
    if not settings.GROWTH_AGENT_ROUTINES_ENABLED or program.status != GrowthProgram.Status.ACTIVE:
        return []
    created_runs = []
    for routine in ensure_routines(program):
        spec = spec_of(routine)
        if spec is None or not _due(routine, today):
            continue
        if spec.needs_open_plan and active_cycle(program) is None:
            continue
        run, created = _create(
            program,
            routine,
            spec,
            key=f"routine:{routine.id}:{today.isoformat()}",
            trigger=AgentRun.Trigger.SCHEDULE,
        )
        AgentRoutine.objects.filter(pk=routine.pk).update(last_run_on=today)
        if created:
            dispatch_run(run.id)
            created_runs.append(run)
    return created_runs


def start_manual(program: GrowthProgram, key: str, email: str, now: datetime) -> AgentRun:
    """The owner starts a routine now. One active run per brand at a time."""
    routine = next((r for r in ensure_routines(program) if r.key == key), None)
    spec = None if routine is None else spec_of(routine)
    if routine is None or spec is None:
        raise RunError("That routine does not exist.")
    if program.status != GrowthProgram.Status.ACTIVE:
        raise RunError("The program is not running, so the agent can't work on it now.")
    if spec.needs_open_plan and active_cycle(program) is None:
        raise RunError("There is no open month plan to work on yet.")
    if AgentRun.objects.filter(program=program, status__in=ACTIVE_STATUSES).exists():
        raise RunError("The agent is already working on this brand. Try again when that run finishes.")
    run_key = f"manual:{program.id}:{key}:{now:%Y%m%d%H%M}"
    run, created = _create(program, routine, spec, key=run_key, trigger=AgentRun.Trigger.MANUAL, email=email)
    if created:
        dispatch_run(run.id)
    return run
