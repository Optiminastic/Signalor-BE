"""Jobs mode: the analysis finishes at the score, the Actions job follows.

Behind PIPELINE_JOBS_ENABLED (default off: the old one-process path runs).
The analysis job marks the run COMPLETE as soon as its score is saved; this module
queues the Actions job through the coordinator (a PipelineJob row, so the
watchdog can recover it) and runs it. Notifications (Slack, webhooks) wait for
``AnalysisRun.actions_ready_at``, which the Actions job sets when it is done.
"""

from __future__ import annotations

import logging
import threading

from django.conf import settings
from django.utils import timezone

from ...models import AnalysisRun, PipelineJob
from . import coordinator, handoff

logger = logging.getLogger("apps")

TASK_NAME = "analyzer.run_pipeline_job"
ACTIONS = "actions"


def pipeline_jobs_enabled() -> bool:
    return bool(getattr(settings, "PIPELINE_JOBS_ENABLED", False))


def enqueue(job: PipelineJob) -> None:
    """Send a queued job to the analysis workers (a thread when there is no broker)."""
    from core import queue

    if queue.is_eager():
        threading.Thread(target=run_pipeline_job, args=(job.pk,), daemon=True).start()
    else:
        queue.send(TASK_NAME, job.pk)


def hand_off_to_actions_job(run: AnalysisRun, ctx: handoff.ActionsContext) -> None:
    """End the analysis job at the score: save the context, mark the run COMPLETE
    (the dashboard shows its numbers now) and queue the Actions job."""
    from ...tasks import accounting

    handoff.save(run.id, ctx)
    run.status = AnalysisRun.Status.COMPLETE
    run.progress = 100
    run.error_message = ""
    run.save()  # actions_ready_at stays empty: no notifications yet
    accounting._record_run_spend(run, run.id)
    PipelineJob.objects.get_or_create(analysis_run=run, kind=ACTIONS, key="")
    coordinator.advance(run.id, enqueue)
    logger.info("Run %d: score ready, Actions job queued", run.id)


def run_actions_job(run: AnalysisRun) -> None:
    """Recommendations, site findings, enrichment; then release the notifications."""
    from core.llm.client import get_collected_logs, start_log_collection

    from ...tasks import accounting
    from ...tasks.analysis import _run_actions_phase

    ctx = handoff.load(run.id)
    if ctx is None:
        raise RuntimeError("the analysis hand-off expired before the Actions job ran")
    from core.llm import usage

    start_log_collection()
    try:
        with usage.for_run(run):
            _run_actions_phase(run, ctx)
    finally:
        # Append (not replace): the analysis job already stored its own AI calls.
        run.refresh_from_db()
        run.llm_logs = (run.llm_logs or []) + get_collected_logs()
        run.save(update_fields=["llm_logs"])
        accounting._record_spend(run)
    run.actions_ready_at = timezone.now()
    run.save(update_fields=["actions_ready_at"])  # Slack and webhooks fire now
    handoff.clear(run.id)


HANDLERS = {ACTIONS: run_actions_job}


def run_pipeline_job(job_id: int) -> None:
    """Run one job: start it (once), do the work, record the outcome, move on."""
    from django.db import close_old_connections

    close_old_connections()
    if not coordinator.start_job(job_id):
        return  # already finished: a redelivered message
    job = PipelineJob.objects.select_related("analysis_run").get(pk=job_id)
    handler = HANDLERS.get(job.kind)
    try:
        if handler is None:
            raise RuntimeError(f"no handler for job kind {job.kind!r}")
        handler(job.analysis_run)
    except Exception as exc:
        logger.exception("Pipeline job %s failed", job)
        coordinator.finish_job(job_id, PipelineJob.Status.FAILED, enqueue, error=str(exc))
        return
    coordinator.finish_job(job_id, PipelineJob.Status.DONE, enqueue)
