"""Dispatch due scheduled analyses to the analysis worker.

Once:         python manage.py run_scheduled_analyses
Keep running: python manage.py run_scheduled_analyses --every 900

Run exactly one copy with --every per deployment (the ``analysis-scheduler`` service). Nothing
ran this in production before, so no brand was ever re-analysed on its schedule.

This command only *dispatches*. The work itself — re-scan, task sync, digest —
runs on the RabbitMQ analysis worker via ``analyzer.run_scheduled_analysis``
(see apps/analyzer/scheduled_runs.py).

It used to call ``run_single_page_analysis`` inline, serially, for every due
brand, inside a cron container with a runtime cap. One slow brand starved the
rest and a timeout killed the batch mid-way, leaving the survivors unrun. Now the
cron finishes in milliseconds and each brand fails independently.

Claiming happens inside the task, not here: this command can overlap with itself
(a tick that outlives its 30-minute window) and the queue is at-least-once, so
the claim has to be where the work is.
"""

from __future__ import annotations

import logging
import signal
import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.analyzer.models import ScheduledAnalysis

logger = logging.getLogger("apps")

MIN_INTERVAL_SEC = 60


class Command(BaseCommand):
    help = "Dispatch due scheduled analyses to the analysis worker."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List what is due without dispatching.",
        )
        parser.add_argument("--every", type=int, default=0, help="Repeat every this many seconds.")

    def handle(self, *args, **options):
        if not options["every"]:
            self._dispatch_due(options)
            return
        interval = max(MIN_INTERVAL_SEC, options["every"])
        stopping = []
        for name in (signal.SIGINT, signal.SIGTERM):
            signal.signal(name, lambda *_: stopping.append(True))
        while not stopping:
            try:
                self._dispatch_due(options)
            except Exception:
                logger.exception("scheduled analyses: this pass failed, trying again next time")
            for _ in range(interval):
                if stopping:
                    break
                time.sleep(1)

    def _dispatch_due(self, options) -> None:
        now = timezone.now()
        due = list(
            ScheduledAnalysis.objects.filter(is_active=True, next_run_at__lte=now).only("id", "email", "url")
        )

        if not due:
            self.stdout.write("No scheduled analyses due.")
            return

        if options["dry_run"]:
            for schedule in due:
                self.stdout.write(f"  would dispatch schedule {schedule.id} ({schedule.url})")
            self.stdout.write(self.style.SUCCESS(f"{len(due)} due. Nothing dispatched."))
            return

        dispatched = 0
        for schedule in due:
            try:
                self._dispatch(schedule.id)
                dispatched += 1
            except Exception:
                logger.exception("failed to dispatch scheduled analysis %s", schedule.id)
                self.stderr.write(f"  dispatch failed for schedule {schedule.id}")

        self.stdout.write(self.style.SUCCESS(f"Dispatched {dispatched} of {len(due)} due analyses."))

    def _dispatch(self, schedule_id: int) -> None:
        """Queue the run, or execute inline when there's no broker (dev / tests)."""
        from core import queue

        if queue.is_eager():
            from apps.analyzer.scheduled_runs import execute_scheduled_analysis

            execute_scheduled_analysis(schedule_id)
        else:
            queue.send(queue.ANALYSIS_SCHEDULED, schedule_id)
