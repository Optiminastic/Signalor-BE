"""
Month-to-month rollover: an active brand always has a current month plan.

Onboarding makes the first plan (``autopilot``). Every plan after that is made
here, from the brand's tick:

1. ``close_finished_cycle``: a plan whose four weeks are over is closed once its
   final weekly snapshot has run (the tracker closes it then) or, if that
   snapshot never lands, ``FINAL_SNAPSHOT_GRACE`` after the plan's last day.
2. ``start_next_cycle``: an active brand with no open plan gets the next one,
   built from the positioning report for its latest analysis. Work already done
   in earlier plans is never planned again (``plan.create_plan``).

Both steps are idempotent and cheap (database only) unless a new positioning
report is needed, and a failed report is never retried in a loop: the plan is
then built from the last good report.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from django.utils import timezone

from ...models import AgentActionLog, GrowthCycle, GrowthProgram, PositioningReport, WeeklySnapshot
from ..positioning import report as positioning
from . import plan as planning
from .schedule import WEEKS_PER_CYCLE

logger = logging.getLogger("apps")

FINAL_SNAPSHOT_GRACE = timedelta(days=3)
MONTH_PLAN_CREATED = "month_plan_created"


def _final_snapshot_settled(cycle: GrowthCycle) -> bool:
    return (
        cycle.snapshots.filter(kind=WeeklySnapshot.Kind.SCHEDULED, week=WEEKS_PER_CYCLE)
        .exclude(status=WeeklySnapshot.Status.PENDING)
        .exists()
    )


def close_finished_cycle(program: GrowthProgram, today: date) -> bool:
    """Closes the active plan if its weeks are over and its final check is settled
    (or overdue). Returns True when a plan was closed."""
    cycle = planning.active_cycle(program)
    if cycle is None or today <= cycle.ends_on:
        return False
    overdue = today > cycle.ends_on + FINAL_SNAPSHOT_GRACE
    if not (overdue or _final_snapshot_settled(cycle)):
        return False
    cycle.status = GrowthCycle.Status.COMPLETED
    cycle.save(update_fields=["status", "updated_at"])
    return True


def _report_ready(program: GrowthProgram) -> bool:
    """True when a complete report for the latest analysis exists, or when that
    report failed (the plan then uses the last good one). Otherwise asks for the
    report once and returns False until it is built."""
    from ...analysis_tasks import dispatch_positioning_report  # noqa: PLC0415  (avoids an import cycle)

    latest = positioning.latest_report(program)
    if latest is not None and latest.status == PositioningReport.Status.PENDING:
        return False
    run = positioning.latest_complete_run(program)
    failed_for_latest_run = (
        latest is not None
        and latest.status == PositioningReport.Status.FAILED
        and run is not None
        and latest.analysis_run_id == run.id
    )
    if failed_for_latest_run:
        return True  # never retry a failed build every tick
    report, needs_build = positioning.request_report(program)
    if needs_build and report is not None:
        dispatch_positioning_report(report.id)
        return False
    # No analysis to report on: plan from the last good report (create_plan refuses if none).
    return True


def start_next_cycle(program: GrowthProgram) -> GrowthCycle | None:
    """Creates the next month plan for an active brand with none open. Returns the new plan."""
    if program.status != GrowthProgram.Status.ACTIVE or planning.active_cycle(program) is not None:
        return None
    if not _report_ready(program):
        return None
    try:
        cycle, created = planning.create_plan(program)
    except planning.PlanError as exc:
        logger.info("growth rollover: no next plan for program %s: %s", program.pk, exc)
        return None
    if created:
        _log_new_plan(program, cycle)
    return cycle if created else None


def _log_new_plan(program: GrowthProgram, cycle: GrowthCycle) -> None:
    from ..execution import audit  # noqa: PLC0415  (audit imports the models layer)

    detail = {
        "starts_on": cycle.starts_on.isoformat(),
        "ends_on": cycle.ends_on.isoformat(),
        "tasks": cycle.tasks.count(),
    }
    audit.record(program, None, MONTH_PLAN_CREATED, AgentActionLog.Outcome.SUCCEEDED, detail)


def advance(program: GrowthProgram, today: date | None = None) -> GrowthCycle | None:
    """The tick step: close a finished plan, then start the next one if none is open."""
    close_finished_cycle(program, today or timezone.now().date())
    return start_next_cycle(program)
