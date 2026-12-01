"""One row per background job of an analysis (docs/implementation/ANALYSIS_PIPELINE_PLAN.md).

The database coordinates the jobs; the queue only delivers them. Status changes
are conditional UPDATEs (services/pipeline/coordinator.py), so two workers can
never start the same job and a redelivered message for a finished job is a no-op."""

from django.db import models

from .run import AnalysisRun


class PipelineJob(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"  # waiting for the jobs it depends on
        QUEUED = "queued", "Queued"  # sent to the queue
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"
        TIMED_OUT = "timed_out", "Timed out"  # watchdog gave up on it
        SKIPPED = "skipped", "Skipped"  # a job it required did not succeed

    analysis_run = models.ForeignKey(AnalysisRun, on_delete=models.CASCADE, related_name="pipeline_jobs")
    kind = models.CharField(max_length=40)
    key = models.CharField(max_length=40, blank=True, default="")  # e.g. the engine name
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    queued_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["analysis_run", "kind", "key"], name="uniq_pipeline_job_per_run")
        ]
        indexes = [models.Index(fields=["status", "queued_at"], name="pipeline_job_status_idx")]

    def __str__(self):
        return f"PipelineJob run={self.analysis_run_id} {self.kind}:{self.key} {self.status}"
