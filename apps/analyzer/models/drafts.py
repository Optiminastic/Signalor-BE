"""Page drafts written by the content agent from a brand's actions."""

from django.db import models

from .run import AnalysisRun
from .tasks import UserAction


class ArticleTemplate(models.Model):
    """A brand's saved article setup (the Content, Structure, Linking ... choices), reused per article."""

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="article_templates"
    )
    name = models.CharField(max_length=80)
    # Validated by services.article_settings.ArticleSettings before it is stored.
    settings = models.JSONField(default=dict, blank=True)
    created_by = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="article_template_unique_name")
        ]

    def __str__(self) -> str:
        return f"Template {self.pk}: {self.name}"


class ContentDraft(models.Model):
    """A new-page draft for one brand, opened and edited on the Content page.

    Written by the growth agent's brand-grounded writer (facts only from the
    approved brand profile and the brand's own site), then fact-checked; the
    check result is kept so the reviewer sees what failed, not a silent pass.
    """

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"  # on the calendar, not written yet
        GENERATING = "generating", "Generating"
        READY = "ready", "Ready"
        PUBLISHED = "published", "Published"  # marked live by the person
        FAILED = "failed", "Failed"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="content_drafts"
    )
    analysis_run = models.ForeignKey(
        AnalysisRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    action = models.ForeignKey(
        UserAction, on_delete=models.SET_NULL, null=True, blank=True, related_name="content_drafts"
    )
    topic = models.CharField(max_length=500)
    # Tracked prompts this page must answer (from a content gap), and how many the
    # finished draft answers according to the coverage check.
    prompts = models.JSONField(default=list, blank=True)
    prompts_answered = models.IntegerField(null=True, blank=True)
    # FAQs are optional per draft; the generated Q&As are kept so they can be put back.
    include_faq = models.BooleanField(default=True)
    faq = models.JSONField(default=list, blank=True)
    # {"awareness": %, "evaluation": %, "decision": %} for the keyword; {} until written.
    funnel = models.JSONField(default=dict, blank=True)
    # Publishing calendar: the day it should go live, its target keyword and that
    # keyword's demand (DataForSEO; null when not looked up or unavailable).
    scheduled_for = models.DateField(null=True, blank=True, db_index=True)
    keyword = models.CharField(max_length=200, blank=True, default="")
    search_volume = models.IntegerField(null=True, blank=True)
    keyword_difficulty = models.IntegerField(null=True, blank=True)
    published_url = models.URLField(max_length=500, blank=True, default="")
    # Where the page was sent as a draft in the brand's CMS (WordPress edit screen).
    cms_edit_url = models.URLField(max_length=500, blank=True, default="")
    published_at = models.DateTimeField(null=True, blank=True)
    title = models.CharField(max_length=300, blank=True, default="")
    meta_description = models.CharField(max_length=300, blank=True, default="")
    markdown = models.TextField(blank=True, default="")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.GENERATING)
    check_passed = models.BooleanField(null=True, blank=True)
    check_issues = models.JSONField(default=list, blank=True)
    error = models.CharField(max_length=500, blank=True, default="")
    # Article setup (services.article_settings), copied from the template at creation so
    # later template edits don't change an article that is already written. {} = the
    # original Content page draft, written exactly as before.
    template = models.ForeignKey(
        ArticleTemplate, on_delete=models.SET_NULL, null=True, blank=True, related_name="drafts"
    )
    settings = models.JSONField(default=dict, blank=True)
    language = models.CharField(max_length=8, blank=True, default="en")
    # A translation points at the article it was translated from.
    translation_of = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="translations"
    )
    # What the writer added around the text: image briefs, the video, links it kept.
    extras = models.JSONField(default=dict, blank=True)
    created_by = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "-created_at"])]

    def __str__(self) -> str:
        return f"Draft {self.pk}: {self.title or self.topic}"


class ContentGap(models.Model):
    """A topic buyers ask AI engines about where no answer names the brand.

    Built from the brand's tracked prompts with no brand mention in recent answers,
    grouped into topics. A gap is drafted into a ContentDraft or dismissed.
    """

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        DRAFTED = "drafted", "Drafted"
        DISMISSED = "dismissed", "Dismissed"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="content_gaps"
    )
    analysis_run = models.ForeignKey(
        AnalysisRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    topic = models.CharField(max_length=200)
    prompts = models.JSONField(default=list)  # [{"id": PromptTrack id, "text": prompt}]
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    draft = models.ForeignKey(
        ContentDraft, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "status"])]

    def __str__(self) -> str:
        return f"Gap {self.pk}: {self.topic}"


class ContentPageAudit(models.Model):
    """The Page Enhancer's saved section audit of one of a brand's pages.

    Saved so reopening a page costs no AI call; a rescan overwrites it.
    ``result`` holds the sections, their gaps and rewrites (see
    ``services.page_section_audit``); ``score`` is the page's 0-100 coverage.
    """

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="content_page_audits"
    )
    analysis_run = models.ForeignKey(
        AnalysisRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    url = models.URLField(max_length=2048)
    result = models.JSONField(default=dict)
    score = models.PositiveSmallIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["url"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "url"], name="uniq_content_page_audit_org_url")
        ]

    def __str__(self) -> str:
        return f"Page audit {self.pk}: {self.url}"
