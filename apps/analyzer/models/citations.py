"""Citation-gap outreach state."""

from django.db import models


class CitationOutreach(models.Model):
    """The user's outreach state for one citation-gap domain.

    Only user-set state lives here. The ranking itself (which domains win which
    prompts) is derived from ``PromptCitation`` on read, so it cannot drift out
    of sync with the prompts it came from.

    Deliberately no ``live`` choice: a domain counts as live only when the brand
    is actually found on it, verified by a search. An outreach tracker whose
    "done" column is self-reported stops reflecting reality within weeks.

    Scoped to the organization rather than a run, because outreach outlives any
    single analysis.
    """

    class Status(models.TextChoices):
        IDENTIFIED = "identified", "Identified"
        PITCHED = "pitched", "Pitched"
        DISMISSED = "dismissed", "Not pursuing"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="citation_outreach"
    )
    domain = models.CharField(max_length=255, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IDENTIFIED)
    note = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("organization", "domain")]
        indexes = [models.Index(fields=["organization", "status"])]

    def __str__(self):
        return f"{self.domain} ({self.status})"


class DomainCategory(models.Model):
    """What kind of site a domain is (Domain analysis on the Overview).

    Shared by every brand: a domain's type is a public fact, so no tenant data is
    stored here. Filled by rules first, then by a batched model call."""

    class Category(models.TextChoices):
        BRAND = "brand", "Brand"
        BLOGS = "blogs", "Blogs & personal sites"
        NEWS = "news", "News / media"
        SOCIAL = "social", "Social media"
        ENCYCLOPEDIA = "encyclopedia", "Encyclopedia"
        EDUCATION = "education", "Education"
        FORUMS = "forums", "Forums & Q&A"
        VENDORS = "vendors", "Competitors & vendors"
        MARKETPLACES = "marketplaces", "Marketplaces & reviews"
        DOCS = "docs", "Documentation & tools"

    class Source(models.TextChoices):
        RULES = "rules", "Rules"
        MODEL = "model", "Model"

    domain = models.CharField(max_length=255, unique=True)
    category = models.CharField(max_length=20, choices=Category.choices)
    source = models.CharField(max_length=10, choices=Source.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
