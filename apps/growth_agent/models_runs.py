"""
Agent runs: the Growth Agent working on its own, on a schedule or on request.

Kept out of ``models.py`` (already large); registered from there so Django finds
it. See ``docs/implementation/PHASE_2_AGENT_RUNS.md``.

- ``AgentRoutine``: a built-in routine switched on for one brand, and when it runs.
- ``AgentRun``: one run of the agent loop, with its budget, spend and outcome.
- ``AgentRunStep``: every tool call a run made or was refused (append-only).
"""

from __future__ import annotations

from django.db import models

STOP_REASON_CHARS = 20
SUMMARY_CHARS = 2000
RESULT_PREVIEW_CHARS = 500


class AgentRoutine(models.Model):
    program = models.ForeignKey(
        "growth_agent.GrowthProgram", on_delete=models.CASCADE, related_name="routines"
    )
    # A key of ``services.runs.routines.CATALOGUE``, or ``custom-<id>`` for one the owner made.
    key = models.CharField(max_length=40)
    # Only for a routine the owner made: its name, what they asked for in their own words,
    # and whether it may add tasks to the plan. Built-in routines keep these empty.
    title = models.CharField(max_length=80, blank=True, default="")
    instruction = models.TextField(blank=True, default="")
    can_plan = models.BooleanField(default=False)
    created_by_email = models.EmailField(blank=True, default="")
    enabled = models.BooleanField(default=True)
    weekday = models.PositiveSmallIntegerField(default=0)  # Monday = 0
    last_run_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["program", "key"], name="growth_routine_unique_key")]

    def __str__(self) -> str:
        return f"AgentRoutine<{self.program_id}:{self.key}>"


class AgentRun(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        STOPPED = "stopped", "Stopped at a limit"
        NEEDS_REVIEW = "needs_review", "Needs review"

    class Trigger(models.TextChoices):
        SCHEDULE = "schedule", "Schedule"
        MANUAL = "manual", "Started by the owner"

    program = models.ForeignKey("growth_agent.GrowthProgram", on_delete=models.CASCADE, related_name="runs")
    routine = models.ForeignKey(AgentRoutine, on_delete=models.SET_NULL, null=True, related_name="runs")
    routine_key = models.CharField(max_length=40)  # kept if the routine row is removed
    trigger = models.CharField(max_length=10, choices=Trigger.choices)
    status = models.CharField(max_length=14, choices=Status.choices, default=Status.QUEUED)
    # One run per routine per day (``routine:<id>:<date>``) or per manual start.
    idempotency_key = models.CharField(max_length=80, unique=True)
    requested_by_email = models.EmailField(blank=True, default="")
    max_steps = models.PositiveSmallIntegerField()
    max_cost_usd = models.DecimalField(max_digits=6, decimal_places=4)
    max_seconds = models.PositiveIntegerField()
    steps = models.PositiveSmallIntegerField(default=0)
    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=8, decimal_places=5, default=0)
    stop_reason = models.CharField(max_length=STOP_REASON_CHARS, blank=True, default="")
    summary = models.TextField(blank=True, default="")
    changed_task_ids = models.JSONField(default=list, blank=True)
    error = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["program", "-created_at"]),
            models.Index(fields=["status", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"AgentRun<{self.pk}:{self.routine_key}:{self.status}>"


class AgentRunStep(models.Model):
    """One tool call in a run. Append-only: written as it happens, never edited."""

    class Verdict(models.TextChoices):
        RAN = "ran", "Ran"
        FAILED = "failed", "Ran and failed"
        REFUSED = "refused", "Refused by policy"

    run = models.ForeignKey(AgentRun, on_delete=models.CASCADE, related_name="step_rows")
    index = models.PositiveSmallIntegerField()
    tool = models.CharField(max_length=60)
    kind = models.CharField(max_length=10, blank=True, default="")
    arguments = models.JSONField(default=dict, blank=True)
    verdict = models.CharField(max_length=8, choices=Verdict.choices)
    failure = models.CharField(max_length=20, blank=True, default="")
    result_preview = models.CharField(max_length=RESULT_PREVIEW_CHARS, blank=True, default="")
    duration_ms = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["run", "index"]
        constraints = [models.UniqueConstraint(fields=["run", "index"], name="growth_run_step_unique_index")]

    def __str__(self) -> str:
        return f"AgentRunStep<{self.run_id}#{self.index}:{self.tool}>"
