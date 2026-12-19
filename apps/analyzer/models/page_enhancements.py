"""Page Enhancer: saved suggestions for one of the brand's pages, and each edit applied from them."""

from __future__ import annotations

from django.db import models
from django.db.models import Q


class PageEnhancement(models.Model):
    """One run of the Page Enhancer on one page: the suggestions and their fact check."""

    class Status(models.TextChoices):
        WORKING = "working", "Working"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="page_enhancements"
    )
    analysis_run = models.ForeignKey(
        "analyzer.AnalysisRun", on_delete=models.SET_NULL, null=True, related_name="page_enhancements"
    )
    url = models.URLField(max_length=1000)
    title = models.CharField(max_length=300, blank=True, default="")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WORKING)
    # [{id, tag, current, proposed, reason}]
    suggestions = models.JSONField(default=list, blank=True)
    check_passed = models.BooleanField(null=True)
    check_issues = models.JSONField(default=list, blank=True)
    error = models.TextField(blank=True, default="")
    created_by = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "-created_at"], name="page_enh_org_recent")]


class PageEdit(models.Model):
    """One suggestion applied to the live page (and possibly undone)."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        APPLYING = "applying", "Applying"
        APPLIED = "applied", "Applied"
        FAILED = "failed", "Failed"
        # The site may have taken the change; checking the live page decides.
        UNKNOWN = "unknown", "Needs checking"
        UNDOING = "undoing", "Undoing"
        UNDONE = "undone", "Undone"

    IN_FLIGHT = (Status.QUEUED, Status.APPLYING, Status.UNDOING)

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="page_edits"
    )
    enhancement = models.ForeignKey(PageEnhancement, on_delete=models.CASCADE, related_name="edits")
    suggestion_id = models.PositiveIntegerField()
    url = models.URLField(max_length=1000)
    original_text = models.TextField()
    new_text = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    # Whether the live page showed the new text when last checked.
    live_ok = models.BooleanField(null=True)
    error = models.TextField(blank=True, default="")
    created_by = models.EmailField(blank=True, default="")
    applied_at = models.DateTimeField(null=True, blank=True)
    undone_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["enhancement", "suggestion_id"],
                condition=Q(status__in=["queued", "applying", "undoing"]),
                name="page_edit_one_in_flight",
            )
        ]
