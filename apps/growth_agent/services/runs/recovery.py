"""
Housekeeping for runs a worker lost, called from each scheduler round.

- A run still ``running`` well past its own time budget lost its worker: it is
  marked ``failed`` (reason ``stale``). It is not restarted, because the steps it
  already took (tasks it may have added) must not be repeated blindly.
- A run still ``queued`` long after it was created lost its queue message: it is
  dispatched again. Claiming is atomic, so a duplicate start is a no-op.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ...models_runs import AgentRun
from .scheduler import dispatch_run

STALE_MARGIN = timedelta(minutes=5)
REQUEUE_AFTER = timedelta(minutes=30)
STALE_REASON = "stale"
STALE_ERROR = "The worker running this stopped before it finished."


def _is_stale(run: AgentRun, now: datetime) -> bool:
    started = run.started_at or run.created_at
    return started + timedelta(seconds=run.max_seconds) + STALE_MARGIN < now


def fail_stale(now: datetime) -> int:
    # Few runs are ever running at once, so the deadline is checked in Python (portable across databases).
    stale_ids = [
        run.id for run in AgentRun.objects.filter(status=AgentRun.Status.RUNNING) if _is_stale(run, now)
    ]
    return AgentRun.objects.filter(pk__in=stale_ids, status=AgentRun.Status.RUNNING).update(
        status=AgentRun.Status.FAILED,
        stop_reason=STALE_REASON,
        error=STALE_ERROR,
        finished_at=now,
        updated_at=now,
    )


def requeue_lost(now: datetime) -> int:
    lost = list(
        AgentRun.objects.filter(
            status=AgentRun.Status.QUEUED, created_at__lt=now - REQUEUE_AFTER
        ).values_list("id", flat=True)
    )
    for run_id in lost:
        dispatch_run(run_id)
    return len(lost)


def recover(now: datetime) -> tuple[int, int]:
    """(runs failed as stale, runs dispatched again)."""
    return fail_stale(now), requeue_lost(now)
