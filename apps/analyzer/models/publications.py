"""Where a Content article was sent: one row per send to WordPress, Shopify or GitHub."""

from __future__ import annotations

from django.db import models
from django.db.models import Q


class ArticlePublication(models.Model):
    class Platform(models.TextChoices):
        WORDPRESS = "wordpress", "WordPress"
        SHOPIFY = "shopify", "Shopify"
        GITHUB = "github", "GitHub"
        WEBFLOW = "webflow", "Webflow"
        WIX = "wix", "Wix"
        HUBSPOT = "hubspot", "HubSpot"
        GHOST = "ghost", "Ghost"
        WEBHOOK = "webhook", "Webhook"

    class Mode(models.TextChoices):
        DRAFT = "draft", "Draft"
        LIVE = "live", "Live"
        SCHEDULED = "scheduled", "Scheduled"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        SENDING = "sending", "Sending"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"
        # The request may have reached the site; check it before sending again.
        UNKNOWN = "unknown", "Needs checking"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="article_publications"
    )
    draft = models.ForeignKey("analyzer.ContentDraft", on_delete=models.CASCADE, related_name="publications")
    platform = models.CharField(max_length=16, choices=Platform.choices)
    mode = models.CharField(max_length=12, choices=Mode.choices, default=Mode.DRAFT)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    publish_at = models.DateTimeField(null=True, blank=True)
    # The exact text approved by the click (title, meta, Markdown); sending stops if it changed.
    content_hash = models.CharField(max_length=64)
    slug = models.CharField(max_length=120)
    external_id = models.CharField(max_length=120, blank=True, default="")
    container_id = models.CharField(max_length=120, blank=True, default="")  # Shopify blog id
    url = models.URLField(max_length=500, blank=True, default="")
    edit_url = models.URLField(max_length=500, blank=True, default="")
    error = models.TextField(blank=True, default="")
    created_by = models.EmailField(blank=True, default="")
    live_ok = models.BooleanField(null=True, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "-created_at"], name="article_pub_org_recent")]
        constraints = [
            models.UniqueConstraint(
                fields=["draft", "platform"],
                condition=Q(status__in=["queued", "sending"]),
                name="article_pub_one_in_flight",
            )
        ]

    def __str__(self) -> str:
        return f"{self.platform} {self.mode} for draft {self.draft_id}: {self.status}"
