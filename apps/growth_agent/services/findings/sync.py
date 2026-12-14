"""
Keeps the Calendar's owner to-dos in step with what the detectors currently find.

For every kind a source evaluated:
- found, no open to-do   -> one is created (unless the owner dismissed that kind recently);
- found, open to-do      -> its title, reason and items are refreshed;
- not found, open to-do  -> it is closed as fixed, with the date, and logged.

A kind a source could not evaluate (no data, a failed fetch) is left alone: an
unknown is never treated as "fixed". Safe to run any number of times.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone

from ...models import AgentActionLog, GrowthCycle, GrowthProgram, GrowthTask
from ..planning.plan import OWNER_CHANNEL, active_cycle
from .detect import Finding

FOUND, FIXED = "finding_opened", "finding_fixed"
DISMISSED_FOR = timedelta(days=14)
SATURDAY = 5
URGENT_IMPACT, NORMAL_IMPACT = 90.0, 50.0


@dataclass
class SyncResult:
    opened: int = 0
    updated: int = 0
    fixed: int = 0


def _workday(day: date, cycle: GrowthCycle) -> date:
    while day.weekday() >= SATURDAY and day < cycle.ends_on:
        day += timedelta(days=1)
    return min(max(day, cycle.starts_on), cycle.ends_on)


def _payload(finding: Finding) -> dict:
    return {"finding": {"how": finding.how, "items": list(finding.items), "urgent": finding.urgent}}


def _fields(finding: Finding) -> dict:
    return {
        "title": finding.title[:300],
        "rationale": finding.why,
        "target_url": finding.url[:2048],
        "impact_score": URGENT_IMPACT if finding.urgent else NORMAL_IMPACT,
        "result_payload": _payload(finding),
    }


def _open(cycle: GrowthCycle, kind: str) -> GrowthTask | None:
    return cycle.tasks.filter(channel=OWNER_CHANNEL, tactic=kind, status=GrowthTask.Status.PLANNED).first()


def _dismissed(cycle: GrowthCycle, kind: str) -> bool:
    since = timezone.now() - DISMISSED_FOR
    return cycle.tasks.filter(
        channel=OWNER_CHANNEL, tactic=kind, status=GrowthTask.Status.SKIPPED, updated_at__gte=since
    ).exists()


def _log(program: GrowthProgram, task: GrowthTask, action: str, detail: dict) -> None:
    from ..execution import audit  # noqa: PLC0415  (audit imports the models layer)

    audit.record(program, task, action, AgentActionLog.Outcome.SUCCEEDED, detail)


def _create(program: GrowthProgram, cycle: GrowthCycle, finding: Finding, today: date) -> None:
    day = _workday(today if finding.urgent else today + timedelta(days=1), cycle)
    task = GrowthTask.objects.create(
        cycle=cycle,
        week=min(4, (day - cycle.starts_on).days // 7 + 1),
        scheduled_for=day,
        channel=OWNER_CHANNEL,
        tactic=finding.kind,
        effort=1,
        **_fields(finding),
    )
    _log(program, task, FOUND, {"kind": finding.kind, "items": len(finding.items)})


def _refresh(task: GrowthTask, finding: Finding) -> bool:
    fields = _fields(finding)
    if all(getattr(task, name) == value for name, value in fields.items()):
        return False
    for name, value in fields.items():
        setattr(task, name, value)
    task.save(update_fields=[*fields, "updated_at"])
    return True


def _close(program: GrowthProgram, task: GrowthTask, today: date) -> None:
    task.status = GrowthTask.Status.DONE
    task.result_payload = {**(task.result_payload or {}), "verified_fixed_on": today.isoformat()}
    task.save(update_fields=["status", "result_payload", "updated_at"])
    _log(program, task, FIXED, {"kind": task.tactic})


def sync(
    program: GrowthProgram, evaluated: Iterable[str], findings: Iterable[Finding], today: date | None = None
) -> SyncResult:
    """``evaluated``: the kinds the caller could check this time. ``findings``: what it found."""
    result = SyncResult()
    cycle = active_cycle(program)
    if cycle is None:
        return result
    today = today or timezone.now().date()
    by_kind = {f.kind: f for f in findings}
    with transaction.atomic():
        for kind in evaluated:
            task, finding = _open(cycle, kind), by_kind.get(kind)
            if finding is None and task is not None:
                _close(program, task, today)
                result.fixed += 1
            elif finding is not None and task is not None:
                result.updated += int(_refresh(task, finding))
            elif finding is not None and not _dismissed(cycle, kind):
                _create(program, cycle, finding, today)
                result.opened += 1
    return result
