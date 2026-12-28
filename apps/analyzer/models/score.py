"""A saved Signalor score per analysis (see services/score_engine.py).

A snapshot, not a live value: it keeps the inputs, what was left out and the
formula version, so changing the formula later never rewrites past scores."""

from django.db import models
from django.utils import timezone

from .run import AnalysisRun


class RunScore(models.Model):
    analysis_run = models.OneToOneField(AnalysisRun, on_delete=models.CASCADE, related_name="score")
    # None = not enough data to score (never stored as 0).
    value = models.FloatField(null=True, blank=True)
    version = models.PositiveSmallIntegerField()
    used = models.JSONField(default=dict)  # input name -> value that counted
    left_out = models.JSONField(default=dict)  # input name -> reason
    weights = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"RunScore run={self.analysis_run_id} value={self.value}"


class GeoPillarScore(models.Model):
    """The ten GEO pillars measured for one analysis (services/geo_pillars/). A snapshot too."""

    analysis_run = models.OneToOneField(AnalysisRun, on_delete=models.CASCADE, related_name="geo_pillars")
    value = models.FloatField(null=True, blank=True)  # 0-100; None = nothing could be measured
    version = models.PositiveSmallIntegerField()
    measured_points = models.PositiveSmallIntegerField(default=0)  # of 100: what the value is based on
    pillars = models.JSONField(default=list)  # one entry per pillar, with its checks
    pages = models.JSONField(default=list)  # the primary pages that were read
    bots = models.JSONField(default=list)  # each AI bot's robots.txt rule and live visit
    llms_txt = models.BooleanField(null=True, blank=True)
    robots_rules = models.TextField(blank=True, default="")  # the robots.txt lines that block an AI bot
    # What the web says about the brand, kept so it is looked up once a month, not per analysis.
    site = models.CharField(max_length=255, blank=True, default="", db_index=True)
    offsite = models.JSONField(default=dict)
    offsite_at = models.DateTimeField(null=True, blank=True)
    # The pages AI cites that leave the brand out (services/geo_pillars/cited.py); empty = not checked.
    cited = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"GeoPillarScore run={self.analysis_run_id} value={self.value}"


class CompetitorAudit(models.Model):
    """The same ten pillars measured on a competitor's site, for one brand. Kept a month: it is
    paid for, so it runs when someone opens it, not on every analysis."""

    class Status(models.TextChoices):
        MEASURING = "measuring", "Measuring"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="competitor_audits"
    )
    site = models.CharField(max_length=255)
    name = models.CharField(max_length=255)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.MEASURING)
    started_at = models.DateTimeField(default=timezone.now)
    value = models.FloatField(null=True, blank=True)
    version = models.PositiveSmallIntegerField(default=0)
    measured_points = models.PositiveSmallIntegerField(default=0)
    pillars = models.JSONField(default=list)
    pages = models.JSONField(default=list)
    bots = models.JSONField(default=list)
    robots_rules = models.TextField(blank=True, default="")
    # The last good result stays readable while a newer one is being measured.
    measured_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "site"], name="uniq_competitor_audit_per_brand")
        ]

    def __str__(self):
        return f"CompetitorAudit {self.site} ({self.status})"
