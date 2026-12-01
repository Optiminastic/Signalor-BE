"""One watchdog pass over pipeline jobs. Schedule it every minute.

Re-queues a job stuck past its time limit once, then gives up on it and moves
the run on (services/pipeline/coordinator.py::watchdog)."""

from django.core.management.base import BaseCommand

from apps.analyzer.services.pipeline.coordinator import watchdog
from apps.analyzer.services.pipeline.jobs import enqueue


class Command(BaseCommand):
    help = "Recover stuck analysis pipeline jobs (run every minute)."

    def handle(self, *args, **options):
        touched = watchdog(enqueue)
        self.stdout.write(f"pipeline watchdog: {touched} job(s) re-queued or timed out")
