"""
Changes the agent wants to make in a brand's connected apps (Notion, Google Docs, ...).

Kept out of ``models.py`` (already large); registered from there so Django finds it.

The agent only *proposes* a change. Nothing is written until the brand's owner approves
that exact change: the approval is tied to a hash of the action and its arguments, the
row moves to ``running`` under a lock before the provider is called, and it is never
sent twice. A call whose outcome is not known is recorded as ``unknown``, not retried.
"""

from __future__ import annotations

from django.db import models

SUMMARY_CHARS = 300


class AppWrite(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for the owner"
        RUNNING = "running", "Approved, being written"
        DONE = "done", "Written"
        FAILED = "failed", "The app refused it"
        UNKNOWN = "unknown", "Sent, outcome not known"
        REJECTED = "rejected", "Rejected by the owner"

    program = models.ForeignKey(
        "growth_agent.GrowthProgram", on_delete=models.CASCADE, related_name="app_writes"
    )
    toolkit = models.CharField(max_length=60)  # the app, e.g. "notion"
    action = models.CharField(max_length=120)  # the provider's action key
    action_name = models.CharField(max_length=200, blank=True, default="")
    arguments = models.JSONField(default=dict)
    # What the change is, in words for the owner. Written by the model, so shown as a claim
    # beside the real action and arguments, never instead of them.
    summary = models.CharField(max_length=SUMMARY_CHARS)
    # sha256 of the action and its arguments: what the owner approves.
    payload_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    result_preview = models.TextField(blank=True, default="")
    error = models.CharField(max_length=300, blank=True, default="")
    decided_by_email = models.EmailField(blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["program", "status"], name="growth_appwrite_status_idx")]

    def __str__(self) -> str:
        return f"AppWrite<{self.program_id}:{self.pk}:{self.status}>"
