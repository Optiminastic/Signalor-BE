"""Signals tracker storage (epic Feature 4). No personal data: no IP address, no user
agent string, no cookie id. A visitor is a hash salted with a key that is deleted
after a day, so it can't be traced back or linked across days."""

from __future__ import annotations

import secrets

from django.db import models

SITE_KEY_BYTES = 9  # 12 url-safe characters
DEFAULT_CURRENCY = "GBP"
MONEY = {"max_digits": 12, "decimal_places": 2}


def new_site_key() -> str:
    return secrets.token_urlsafe(SITE_KEY_BYTES)


class TrackerSite(models.Model):
    """A brand's tracker. The key is public: it sits in the brand's page source."""

    organization = models.OneToOneField(
        "organizations.Organization", on_delete=models.CASCADE, related_name="tracker_site"
    )
    key = models.CharField(max_length=40, unique=True, default=new_site_key)
    # Hosts besides the brand's own domain that may send events (e.g. a shop subdomain).
    extra_domains = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    # Revenue sums only conversions in this currency; no exchange rates are guessed.
    currency = models.CharField(max_length=3, default=DEFAULT_CURRENCY)
    rotated_at = models.DateTimeField(null=True, blank=True)
    first_event_at = models.DateTimeField(null=True, blank=True)
    # When the site's middleware started reporting pageviews from the server.
    server_pageviews_at = models.DateTimeField(null=True, blank=True)
    last_event_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"TrackerSite<{self.organization_id}>"


class TrackedVisit(models.Model):
    """One visit: the same anonymous visitor with under 30 minutes between events.
    Attribution is decided once, from the first page of the visit."""

    class Source(models.TextChoices):
        PLACEMENT = "placement", "Tagged Signalor link"
        BACKLINK = "backlink", "Backlink site"
        AI = "ai", "AI engine"
        SEARCH = "search", "Search"
        REFERRAL = "referral", "Other site"
        DIRECT = "direct", "Direct"

    site = models.ForeignKey(TrackerSite, on_delete=models.CASCADE, related_name="visits")
    visitor_hash = models.CharField(max_length=64)
    started_at = models.DateTimeField()
    last_seen_at = models.DateTimeField()
    landing_path = models.CharField(max_length=512, blank=True, default="")
    source = models.CharField(max_length=12, choices=Source.choices)
    # The referring host, or the engine's name for AI visits.
    source_detail = models.CharField(max_length=255, blank=True, default="")
    # The ledger action credited ("growth_task:812"), or "" when none can be named.
    action_id = models.CharField(max_length=64, blank=True, default="")
    tagged = models.BooleanField(default=False)  # arrived through a signed placement tag
    country = models.CharField(max_length=2, blank=True, default="")
    device = models.CharField(max_length=10, blank=True, default="")
    browser = models.CharField(max_length=20, blank=True, default="")
    pageviews = models.PositiveIntegerField(default=0)
    engaged_seconds = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["site", "started_at"]),
            models.Index(fields=["site", "action_id", "started_at"]),
            models.Index(fields=["site", "visitor_hash", "last_seen_at"]),
        ]


class TrackedPageview(models.Model):
    visit = models.ForeignKey(TrackedVisit, on_delete=models.CASCADE, related_name="pages")
    # The script's id for this pageview; unique, so a resent beacon is stored once.
    event_id = models.UUIDField(unique=True)
    # The browser script's id for the same page, when the server reported it first.
    alias_id = models.UUIDField(unique=True, null=True, blank=True)
    path = models.CharField(max_length=512, blank=True, default="")
    at = models.DateTimeField()
    seconds_visible = models.PositiveIntegerField(default=0)
    max_scroll = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["visit", "at"])]


class TrackedDaily(models.Model):
    """Daily totals per source and action, rebuilt from visits; kept after the raw
    visits expire (90 days)."""

    site = models.ForeignKey(TrackerSite, on_delete=models.CASCADE, related_name="daily")
    day = models.DateField()
    source = models.CharField(max_length=12)
    action_id = models.CharField(max_length=64, blank=True, default="")
    visits = models.PositiveIntegerField(default=0)
    tagged_visits = models.PositiveIntegerField(default=0)
    pageviews = models.PositiveIntegerField(default=0)
    engaged_seconds = models.PositiveIntegerField(default=0)
    carts = models.PositiveIntegerField(default=0)
    checkouts = models.PositiveIntegerField(default=0)
    orders = models.PositiveIntegerField(default=0)
    # In the site's currency at rebuild time.
    revenue = models.DecimalField(default=0, **MONEY)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["site", "day", "source", "action_id"], name="signals_daily_unique"
            )
        ]
        indexes = [models.Index(fields=["site", "action_id", "day"])]


class TrackedConversion(models.Model):
    """Add to cart, checkout or purchase, attached to the visit it happened in. The
    store's order id is never stored: only a salted hash, to skip a repeated purchase
    (a reloaded thank-you page)."""

    class Kind(models.TextChoices):
        CART = "cart", "Add to cart"
        CHECKOUT = "checkout", "Checkout"
        PURCHASE = "purchase", "Purchase"

    site = models.ForeignKey(TrackerSite, on_delete=models.CASCADE, related_name="conversions")
    visit = models.ForeignKey(TrackedVisit, on_delete=models.CASCADE, related_name="conversions")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    value = models.DecimalField(default=0, **MONEY)
    currency = models.CharField(max_length=3, blank=True, default="")
    # sha256(site, order id) for purchases that carry one; "" otherwise.
    order_hash = models.CharField(max_length=64, blank=True, default="")
    # True when the store's own server reported it (not the visitor's browser).
    verified = models.BooleanField(default=False)
    event_id = models.UUIDField(unique=True)
    at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["site", "order_hash"],
                condition=~models.Q(order_hash=""),
                name="signals_conversion_order_once",
            )
        ]
        indexes = [models.Index(fields=["site", "kind", "at"]), models.Index(fields=["visit"])]


class ActionOutcome(models.Model):
    """The outcome engine's latest result for one action (Feature 8), recomputed
    nightly by run_signals_outcomes. Derived data: safe to rebuild at any time."""

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="action_outcomes"
    )
    action_id = models.CharField(max_length=64)
    result = models.CharField(max_length=10)
    why = models.CharField(max_length=500)
    window_days = models.PositiveSmallIntegerField(null=True, blank=True)
    signal = models.CharField(max_length=120, blank=True, default="")
    before = models.FloatField(null=True, blank=True)
    after = models.FloatField(null=True, blank=True)
    computed_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "action_id"], name="signals_outcome_once")
        ]


class ProductAudit(models.Model):
    """One run of the Shopping > Product pages audit for a brand."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="product_audits"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED, db_index=True)
    site_url = models.URLField(max_length=2048, blank=True, default="")
    pages_checked = models.PositiveIntegerField(default=0)
    pages_failed = models.PositiveIntegerField(default=0)
    product_count = models.PositiveIntegerField(default=0)
    ready_count = models.PositiveIntegerField(default=0)
    avg_score = models.PositiveSmallIntegerField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True, default="")
    error = models.CharField(max_length=500, blank=True, default="")
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["organization", "created_at"])]


class ProductAuditPage(models.Model):
    """One product page in an audit: what it shows and what to fix."""

    audit = models.ForeignKey(ProductAudit, on_delete=models.CASCADE, related_name="pages")
    url = models.URLField(max_length=2048)
    title = models.CharField(max_length=300, blank=True, default="")
    name = models.CharField(max_length=300, blank=True, default="")
    score = models.PositiveSmallIntegerField(default=0)
    ready = models.BooleanField(default=False)
    price = models.CharField(max_length=40, blank=True, default="")
    currency = models.CharField(max_length=3, blank=True, default="")
    availability = models.CharField(max_length=40, blank=True, default="")
    image_count = models.PositiveIntegerField(default=0)
    issues = models.JSONField(default=list, blank=True)
    description_hash = models.CharField(max_length=32, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["audit", "score"])]


class AiMentionConfig(models.Model):
    """Per-brand settings for AI mentions. Blank market = derived from the site."""

    organization = models.OneToOneField(
        "organizations.Organization", on_delete=models.CASCADE, related_name="ai_mention_config"
    )
    market = models.CharField(max_length=2, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class AiMentionSnapshot(models.Model):
    """One refresh of AI mentions for a brand (DataForSEO LLM Mentions)."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="ai_mention_snapshots"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED, db_index=True)
    market = models.CharField(max_length=2, default="US")
    brand_domain = models.CharField(max_length=253, blank=True, default="")
    # {"<domain>": {"mentions": int, "ai_search_volume": int, "platforms": {"chat_gpt": {...}, "google": {...}}}}
    totals = models.JSONField(default=dict, blank=True)
    calls = models.PositiveSmallIntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=8, decimal_places=4, default=0)
    error = models.CharField(max_length=500, blank=True, default="")
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["organization", "created_at"])]


class AiMentionQuestion(models.Model):
    """A real question asked of an AI engine: one the brand is in, or a gap."""

    class Kind(models.TextChoices):
        BRAND = "brand", "Mentions you"
        GAP = "gap", "Competitors only"

    snapshot = models.ForeignKey(AiMentionSnapshot, on_delete=models.CASCADE, related_name="questions")
    kind = models.CharField(max_length=5, choices=Kind.choices)
    platform = models.CharField(max_length=20)
    question = models.CharField(max_length=500)
    ai_search_volume = models.PositiveIntegerField(default=0)
    answer_excerpt = models.CharField(max_length=600, blank=True, default="")
    sources = models.JSONField(default=list, blank=True)
    brand_cited = models.BooleanField(default=False)
    competitors_named = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["snapshot", "kind", "ai_search_volume"])]


class ShoppingCheck(models.Model):
    """One Google Shopping check of a brand's audited products (DataForSEO Merchant)."""

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="shopping_checks"
    )
    audit = models.ForeignKey(
        ProductAudit, on_delete=models.SET_NULL, null=True, related_name="shopping_checks"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING, db_index=True)
    market = models.CharField(max_length=2, default="US")
    products_checked = models.PositiveSmallIntegerField(default=0)
    found_count = models.PositiveSmallIntegerField(default=0)
    undercut_count = models.PositiveSmallIntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=8, decimal_places=4, default=0)
    error = models.CharField(max_length=500, blank=True, default="")
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["organization", "created_at"])]


class ShoppingListing(models.Model):
    """One product's Google Shopping result: found or not, price, other sellers."""

    class State(models.TextChoices):
        SEARCHING = "searching", "Waiting for the search"
        SUBMITTING_SELLERS = "submitting", "Asking for sellers"
        SELLERS = "sellers", "Waiting for sellers"
        DONE = "done", "Done"
        FAILED = "failed", "Couldn't check"
        EXPIRED = "expired", "Timed out"
        SKIPPED = "skipped", "Skipped (budget)"

    shopping_check = models.ForeignKey(ShoppingCheck, on_delete=models.CASCADE, related_name="listings")
    page = models.ForeignKey(ProductAuditPage, on_delete=models.CASCADE, related_name="shopping_listings")
    keyword = models.CharField(max_length=300)
    state = models.CharField(max_length=12, choices=State.choices, default=State.SEARCHING, db_index=True)
    search_task_id = models.CharField(max_length=64, blank=True, default="")
    sellers_task_id = models.CharField(max_length=64, blank=True, default="")
    found = models.BooleanField(null=True)
    rank = models.PositiveSmallIntegerField(null=True, blank=True)
    price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, blank=True, default="")
    price_mismatch = models.BooleanField(default=False)
    rating = models.FloatField(null=True, blank=True)
    reviews_count = models.PositiveIntegerField(null=True, blank=True)
    shopping_url = models.URLField(max_length=2048, blank=True, default="")
    product_ids = models.JSONField(default=dict, blank=True)  # product_id / data_docid / gid
    sellers = models.JSONField(default=list, blank=True)
    cheapest_other = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    is_cheapest = models.BooleanField(null=True)
    competitors = models.JSONField(default=list, blank=True)
    error = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["state", "created_at"])]


class ReviewSource(models.Model):
    """Where a brand's reviews come from: its Google listing (cid) or Trustpilot page (domain)."""

    class Kind(models.TextChoices):
        GOOGLE = "google", "Google"
        TRUSTPILOT = "trustpilot", "Trustpilot"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="review_sources"
    )
    kind = models.CharField(max_length=12, choices=Kind.choices)
    external_id = models.CharField(max_length=255)  # Google cid, or the Trustpilot domain
    name = models.CharField(max_length=255, blank=True, default="")
    url = models.URLField(max_length=2048, blank=True, default="")
    matched_at = models.DateTimeField(auto_now_add=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "kind"], name="uniq_review_source_org_kind")
        ]


class ReviewRefresh(models.Model):
    """One refresh of a brand's reviews across its sources."""

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="review_refreshes"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING, db_index=True)
    notes = models.JSONField(
        default=list, blank=True
    )  # e.g. "No Google Business listing found for your domain."
    cost_usd = models.DecimalField(max_digits=8, decimal_places=4, default=0)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["organization", "created_at"])]


class ReviewSnapshot(models.Model):
    """One source's reviews at one refresh: its rating and the newest reviews."""

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for results"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"
        EXPIRED = "expired", "Timed out"

    refresh = models.ForeignKey(ReviewRefresh, on_delete=models.CASCADE, related_name="snapshots")
    source = models.ForeignKey(ReviewSource, on_delete=models.CASCADE, related_name="snapshots")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    task_id = models.CharField(max_length=64, blank=True, default="")
    rating = models.FloatField(null=True, blank=True)
    total_reviews = models.PositiveIntegerField(null=True, blank=True)
    fetched = models.PositiveSmallIntegerField(default=0)
    breakdown = models.JSONField(default=dict, blank=True)  # {"1": n, ..., "5": n} over fetched reviews
    reply_rate = models.FloatField(null=True, blank=True)
    recent_avg = models.FloatField(null=True, blank=True)
    highlights = models.JSONField(default=list, blank=True)
    error = models.CharField(max_length=300, blank=True, default="")
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)


class Review(models.Model):
    """One review (third-party text, stored plain)."""

    snapshot = models.ForeignKey(ReviewSnapshot, on_delete=models.CASCADE, related_name="reviews")
    review_id = models.CharField(max_length=255, blank=True, default="")
    rating = models.PositiveSmallIntegerField(null=True, blank=True)
    title = models.CharField(max_length=300, blank=True, default="")
    text = models.CharField(max_length=1000, blank=True, default="")
    author = models.CharField(max_length=120, blank=True, default="")
    posted_at = models.DateTimeField(null=True, blank=True)
    replied = models.BooleanField(default=False)
    reply_excerpt = models.CharField(max_length=300, blank=True, default="")
    url = models.URLField(max_length=2048, blank=True, default="")
    verified = models.BooleanField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["snapshot", "rating"])]
