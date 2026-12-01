"""A saved Signalor score per analysis (see services/score_engine.py).

A snapshot, not a live value: it keeps the inputs, what was left out and the
formula version, so changing the formula later never rewrites past scores."""

from django.db import models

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
