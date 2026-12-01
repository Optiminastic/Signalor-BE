"""Decides what runs next. The database coordinates; the queue only delivers.

Deterministic rules, no AI. Every status change is a conditional UPDATE
(``filter(status=...).update(...)``), so:
- two workers calling ``advance`` at once can never queue the same job twice;
- a redelivered message for a finished job does nothing (``start_job`` returns False);
- "when all engines are done, score" needs no chord: whichever call sees the
  last engine finish queues the score, exactly once.

``enqueue`` is injected (the Celery adapter in 2c; a list in tests), so this
module never imports a queue client.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import timedelta

from django.utils import timezone

from ...models import AnalysisRun, PipelineJob
from .graph import ENGINE, GRAPH, SPECS

S = PipelineJob.Status
TERMINAL = frozenset({S.DONE, S.FAILED, S.TIMED_OUT, S.SKIPPED})
ACTIVE = (S.QUEUED, S.RUNNING)
MAX_ATTEMPTS = 2  # the first run plus one watchdog retry

Enqueue = Callable[[PipelineJob], None]
JobKey = tuple[str, str]  # (kind, key)


def create_jobs(run: AnalysisRun, engines: Iterable[str]) -> None:
    """One pending row per job in the graph (one per engine). Safe to call twice."""
    rows = []
    for spec in GRAPH:
        keys = list(engines) if spec.kind == ENGINE else [""]
        rows += [PipelineJob(analysis_run=run, kind=spec.kind, key=k) for k in keys]
    PipelineJob.objects.bulk_create(rows, ignore_conflicts=True)


def decide(jobs: dict[JobKey, str]) -> tuple[list[JobKey], list[JobKey]]:
    """Pure: given every job's status, the pending jobs to queue and the ones to skip.

    A pending job is ready when every job it depends on is finished. It is skipped
    instead when a *required* dependency finished without succeeding."""
    by_kind: dict[str, list[str]] = {}
    for (kind, _key), status in jobs.items():
        by_kind.setdefault(kind, []).append(status)
    to_queue, to_skip = [], []
    for job, status in jobs.items():
        if status != S.PENDING:
            continue
        deps = SPECS[job[0]].depends_on
        if any(st not in TERMINAL for d in deps for st in by_kind.get(d.kind, [])):
            continue  # still waiting
        required_ok = all(st == S.DONE for d in deps if d.required for st in by_kind.get(d.kind, []))
        (to_queue if required_ok else to_skip).append(job)
    return to_queue, to_skip


def _statuses(run_id: int) -> dict[JobKey, str]:
    return {
        (k, key): st
        for k, key, st in PipelineJob.objects.filter(analysis_run_id=run_id).values_list(
            "kind", "key", "status"
        )
    }


def advance(run_id: int, enqueue: Enqueue) -> list[PipelineJob]:
    """Queue every job that just became ready (and skip the ones that never can)."""
    queued: list[PipelineJob] = []
    while True:
        to_queue, to_skip = decide(_statuses(run_id))
        if not to_queue and not to_skip:
            return queued
        now = timezone.now()
        pending = PipelineJob.objects.filter(analysis_run_id=run_id, status=S.PENDING)
        for kind, key in to_skip:
            pending.filter(kind=kind, key=key).update(status=S.SKIPPED, finished_at=now)
        for kind, key in to_queue:
            won = pending.filter(kind=kind, key=key).update(status=S.QUEUED, queued_at=now, attempts=1)
            if won:  # another worker may have queued it first
                job = PipelineJob.objects.get(analysis_run_id=run_id, kind=kind, key=key)
                queued.append(job)
                enqueue(job)
        if not to_skip:
            return queued


def start_job(job_id: int) -> bool:
    """Mark a delivered job running. False means don't run it (already finished)."""
    return bool(
        PipelineJob.objects.filter(pk=job_id, status__in=ACTIVE).update(
            status=S.RUNNING, started_at=timezone.now()
        )
    )


def finish_job(job_id: int, status: str, enqueue: Enqueue, error: str = "") -> list[PipelineJob]:
    """Record a job's outcome, then queue whatever it was holding up."""
    if status not in TERMINAL:
        raise ValueError(f"not a finished status: {status}")
    job = PipelineJob.objects.filter(pk=job_id).first()
    if job is None:
        return []
    PipelineJob.objects.filter(pk=job_id, status__in=ACTIVE).update(
        status=status, finished_at=timezone.now(), error=error[:2000]
    )
    return advance(job.analysis_run_id, enqueue)


def watchdog(enqueue: Enqueue, now=None) -> int:
    """Re-queue jobs stuck past their time limit once, then give up on them.
    Returns how many jobs it touched. Run every minute by the scheduler."""
    now = now or timezone.now()
    touched = 0
    for job in PipelineJob.objects.filter(status__in=ACTIVE).exclude(queued_at=None):
        limit = timedelta(seconds=SPECS[job.kind].time_limit_sec)
        if job.queued_at + limit > now:
            continue
        stuck = PipelineJob.objects.filter(pk=job.pk, status=job.status, queued_at=job.queued_at)
        if job.attempts < MAX_ATTEMPTS:
            if stuck.update(status=S.QUEUED, queued_at=now, attempts=job.attempts + 1):
                job.refresh_from_db()
                enqueue(job)
                touched += 1
        elif stuck.update(status=S.TIMED_OUT, finished_at=now, error="stuck past its time limit"):
            touched += 1
            advance(job.analysis_run_id, enqueue)
    return touched
