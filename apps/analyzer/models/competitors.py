"""Competitors discovered for a run."""

from django.db import models

from .run import AnalysisRun, PageScore


class Competitor(models.Model):
    analysis_run = models.ForeignKey(AnalysisRun, on_delete=models.CASCADE, related_name="competitors")
    name = models.CharField(max_length=255)
    url = models.URLField(max_length=2048)
    industry = models.CharField(max_length=255, blank=True, default="")
    tier = models.CharField(max_length=20, blank=True, default="")
    target_market = models.CharField(max_length=80, blank=True, default="")
    geography = models.CharField(max_length=80, blank=True, default="")
    pricing_model = models.CharField(max_length=80, blank=True, default="")
    estimated_revenue_band = models.CharField(max_length=40, blank=True, default="")
    # How the competitor was found: grounded in live search results, or named in the
    # brand's own AI answers (pipeline/competitors_from_answers.py).
    discovery_source = models.CharField(
        max_length=12,
        choices=[("search", "Search"), ("ai_answers", "AI answers")],
        default="search",
        # The database supplies it too, so code that predates this column (a worker
        # mid-deploy) can still insert competitors instead of hitting NOT NULL.
        db_default="search",
    )
    positioning = models.CharField(max_length=240, blank=True, default="")
    relevance_score = models.IntegerField(null=True, blank=True)
    composite_score = models.FloatField(null=True, blank=True)
    scored = models.BooleanField(default=False)
    page_score = models.OneToOneField(
        PageScore, on_delete=models.SET_NULL, null=True, blank=True, related_name="competitor"
    )

    def __str__(self):
        return f"{self.name} ({self.url})"


class CompetitorChoice(models.Model):
    """A brand owner's own decision about one competitor, kept across analyses.

    ``added``: always track it (re-added to every new analysis). ``removed``: never
    track it, even if the AI answers name it. One row per brand and competitor key
    (``own_brand.brand_key`` of the name), so the latest decision wins.
    """

    class Choice(models.TextChoices):
        ADDED = "added", "Added"
        REMOVED = "removed", "Removed"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="competitor_choices"
    )
    key = models.CharField(max_length=120)
    name = models.CharField(max_length=255)
    url = models.URLField(max_length=2048, blank=True, default="")
    choice = models.CharField(max_length=8, choices=Choice.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "key"], name="uniq_competitor_choice_per_brand")
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.choice})"
