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


class BacklinkRequest(models.Model):
    """A customer asking us to get them onto a cited site we don't sell yet.

    Free: nothing is charged here. When staff can get the site they list it in the
    marketplace, and the customer orders it there at the shown price. So there is no
    "available" status: whether the site is for sale is read from the catalogue.
    """

    class Status(models.TextChoices):
        NEW = "new", "New"
        WORKING = "working", "Working on it"
        DECLINED = "declined", "Not possible"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="backlink_requests"
    )
    domain = models.CharField(max_length=255, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    requested_by = models.EmailField(blank=True, default="")
    # How many of the brand's prompts the site was cited for when it was requested.
    prompts = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("organization", "domain")]
        indexes = [models.Index(fields=["status", "-created_at"])]

    def __str__(self):
        return f"{self.domain} ({self.status})"


class DomainCategory(models.Model):
    """What kind of site a domain is (Domain analysis on the Overview).

    Shared by every brand: a domain's type is a public fact, so no tenant data is
    stored here. Holds the model's labels; well-known sites come from
    ``services/domain_types.py`` and are not stored."""

    class Category(models.TextChoices):
        BRAND = "brand", "Brand (Owned)"
        REVIEWS = "reviews", "Review Platforms"
        MARKETPLACES = "marketplaces", "Marketplaces & App Stores"
        DIRECTORIES = "directories", "Directories & Listings"
        NEWS = "news", "Editorial, News & Trade Media"
        RESEARCH = "research", "Analyst, Research & Benchmark Sites"
        SOCIAL = "social", "Social Media"
        FORUMS = "forums", "Community & Q&A Forums"
        VIDEO = "video", "Video & Streaming Platforms"
        BLOGS = "blogs", "Independent Blogs & Listicles"
        DOCS = "docs", "Documentation, APIs & Dev Hubs"
        INSTITUTIONAL = "institutional", "Institutional, Edu, Gov & Reference"
        VENDORS = "vendors", "Competitors & Vendors"

    class Source(models.TextChoices):
        RULES = "rules", "Rules"
        MODEL = "model", "Model"

    domain = models.CharField(max_length=255, unique=True)
    category = models.CharField(max_length=20, choices=Category.choices)
    source = models.CharField(max_length=10, choices=Source.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class DomainTopic(models.Model):
    """What a website is about, as marketplace niches ("Health", "Software").

    Used to suggest a site we sell for a cited one we don't. Shared by every brand, like
    DomainCategory: public facts only. An empty list means the model saw no clear topic."""

    domain = models.CharField(max_length=255, unique=True)
    topics = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "analyzer_domain_topic"

    def __str__(self) -> str:
        return f"{self.domain}: {', '.join(self.topics) or 'no clear topic'}"
