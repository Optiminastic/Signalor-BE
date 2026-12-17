import os

from cryptography.fernet import Fernet
from django.db import models


def _get_fernet():
    key = os.getenv("ENCRYPTION_KEY")
    if not key:
        raise ValueError("ENCRYPTION_KEY environment variable is not set")
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_token(plaintext: str) -> str:
    return _get_fernet().encrypt(plaintext.encode()).decode()


def decrypt_token(ciphertext: str) -> str:
    return _get_fernet().decrypt(ciphertext.encode()).decode()


class Integration(models.Model):
    class Provider(models.TextChoices):
        GOOGLE_ANALYTICS = "google_analytics", "Google Analytics"
        GOOGLE_SEARCH_CONSOLE = "google_search_console", "Google Search Console"
        SHOPIFY = "shopify", "Shopify"
        WORDPRESS = "wordpress", "WordPress"
        WOOCOMMERCE = "woocommerce", "WooCommerce"
        WEBFLOW = "webflow", "Webflow"
        NEXTJS = "nextjs", "Next.js"
        FRAMER = "framer", "Framer"
        # GitHub is a provider like any other. Its install details live in
        # ``metadata`` (installation_id, repo_full_name, ...), which is what
        # that field is for - see apps/github_agent/models.GithubInstallation,
        # a per-vendor copy of this table that docs/app-boundaries.md §10.1
        # folds back in.
        GITHUB = "github", "GitHub"
        # Notification target rather than a data source: the bot token lives in
        # access_token_encrypted, the workspace/channel in metadata.
        SLACK = "slack", "Slack"
        GMAIL = "gmail", "Gmail"
        # Contact finders for Growth Agent outreach: the brand's own API key
        # lives in access_token_encrypted, its last 4 characters in metadata.
        HUNTER = "hunter", "Hunter"
        APOLLO = "apollo", "Apollo"
        # Social scheduling for the Growth Agent (OAuth tokens, like Hunter and Apollo).
        BUFFER = "buffer", "Buffer"
        # Keyword data for the Growth Agent: the brand's own API key (encrypted),
        # used instead of Signalor's built-in DataForSEO when connected.
        SEMRUSH = "semrush", "Semrush"
        AHREFS = "ahrefs", "Ahrefs"
        # Blogs for Content articles, with the owner's own key (encrypted); Webflow
        # (above) is used the same way.
        WIX = "wix", "Wix"
        HUBSPOT = "hubspot", "HubSpot"
        GHOST = "ghost", "Ghost"
        # The owner's own endpoint for Content articles: the address in metadata,
        # the signing secret (made by us) in access_token_encrypted.
        WEBHOOK = "webhook", "Webhook"

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="integrations",
    )
    provider = models.CharField(max_length=30, choices=Provider.choices)
    is_active = models.BooleanField(default=True)

    # Encrypted provider credentials (tokens/passwords)
    access_token_encrypted = models.TextField(blank=True, default="")
    refresh_token_encrypted = models.TextField(blank=True, default="")
    token_expiry = models.DateTimeField(null=True, blank=True)

    # Provider-specific metadata (e.g. GA4 property_id, Shopify domain, WP site_url)
    metadata = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("organization", "provider")]
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["provider"]),
        ]

    def __str__(self):
        return f"{self.organization.name} - {self.get_provider_display()}"

    def set_access_token(self, token: str):
        self.access_token_encrypted = encrypt_token(token)

    def get_access_token(self) -> str:
        if not self.access_token_encrypted:
            return ""
        return decrypt_token(self.access_token_encrypted)

    def set_refresh_token(self, token: str):
        self.refresh_token_encrypted = encrypt_token(token)

    def get_refresh_token(self) -> str:
        if not self.refresh_token_encrypted:
            return ""
        return decrypt_token(self.refresh_token_encrypted)


class GADataSnapshot(models.Model):
    integration = models.ForeignKey(
        Integration,
        on_delete=models.CASCADE,
        related_name="ga_snapshots",
    )
    # Date range this snapshot covers
    date_start = models.DateField()
    date_end = models.DateField()

    # Summary metrics
    sessions = models.IntegerField(default=0)
    organic_sessions = models.IntegerField(default=0)
    bounce_rate = models.FloatField(default=0)
    avg_session_duration = models.FloatField(default=0)  # seconds

    # Detailed data stored as JSON
    top_pages = models.JSONField(default=list, blank=True)
    # [{"path": "/page", "sessions": 100, "bounce_rate": 0.5}, ...]

    traffic_sources = models.JSONField(default=list, blank=True)
    # [{"source": "google", "medium": "organic", "sessions": 50}, ...]

    daily_trend = models.JSONField(default=list, blank=True)
    # [{"date": "2026-01-01", "sessions": 100, "organic_sessions": 60}, ...]

    countries = models.JSONField(default=list, blank=True)
    # [{"country": "India", "country_id": "IN", "sessions": 5000}, ...]

    # Sync metadata
    sync_status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("syncing", "Syncing"),
            ("complete", "Complete"),
            ("failed", "Failed"),
        ],
        default="pending",
    )
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["integration", "-created_at"]),
        ]

    def __str__(self):
        return f"GA Snapshot {self.date_start} - {self.date_end} ({self.sync_status})"


class GSCDataSnapshot(models.Model):
    integration = models.ForeignKey(
        Integration,
        on_delete=models.CASCADE,
        related_name="gsc_snapshots",
    )
    # Date range this snapshot covers
    date_start = models.DateField()
    date_end = models.DateField()

    # Summary metrics (totals over the date range)
    clicks = models.IntegerField(default=0)
    impressions = models.IntegerField(default=0)
    ctr = models.FloatField(default=0)  # 0..1
    position = models.FloatField(default=0)  # average position

    # Detailed data stored as JSON
    daily_trend = models.JSONField(default=list, blank=True)
    # [{"date": "2026-01-01", "clicks": 10, "impressions": 200, "ctr": 0.05, "position": 12.3}, ...]

    top_queries = models.JSONField(default=list, blank=True)
    # [{"query": "geo analyzer", "clicks": 5, "impressions": 100, "ctr": 0.05, "position": 8.1}, ...]

    top_pages = models.JSONField(default=list, blank=True)
    # [{"page": "https://site/x", "clicks": 5, "impressions": 100, "ctr": 0.05, "position": 8.1}, ...]

    countries = models.JSONField(default=list, blank=True)
    # [{"country": "ind", "clicks": 50, "impressions": 900, "ctr": 0.05, "position": 11.2}, ...]

    # Sync metadata
    sync_status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("syncing", "Syncing"),
            ("complete", "Complete"),
            ("failed", "Failed"),
        ],
        default="pending",
    )
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["integration", "-created_at"]),
        ]

    def __str__(self):
        return f"GSC Snapshot {self.date_start} - {self.date_end} ({self.sync_status})"


class GSCIndexStatusSnapshot(models.Model):
    """
    Cached result of a per-URL URL-Inspection pass over the property's sitemap
    URLs — the authoritative Indexed / Not-indexed split (same data as Search
    Console's "Page indexing" report, which has no bulk API). Refreshed by a
    background sync because the inspection pass is slow and rate-limited.
    """

    integration = models.ForeignKey(
        Integration,
        on_delete=models.CASCADE,
        related_name="gsc_index_snapshots",
    )

    # Counts
    checked_count = models.IntegerField(default=0)
    indexed_count = models.IntegerField(default=0)
    not_indexed_count = models.IntegerField(default=0)
    sitemap_total = models.IntegerField(default=0)
    submitted = models.IntegerField(default=0)

    # Per-page verdicts:
    # [{"url": "...", "on_google": true, "coverage_state": "Submitted and indexed",
    #   "verdict": "PASS", "last_crawl_time": "...", "robots_txt_state": "...",
    #   "indexing_state": "..."}, ...]
    pages = models.JSONField(default=list, blank=True)

    sync_status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("syncing", "Syncing"),
            ("complete", "Complete"),
            ("failed", "Failed"),
        ],
        default="pending",
    )
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["integration", "-created_at"]),
        ]

    def __str__(self):
        return f"GSC Index Status {self.indexed_count}/{self.checked_count} ({self.sync_status})"


class ShopifyDataSnapshot(models.Model):
    integration = models.ForeignKey(
        Integration,
        on_delete=models.CASCADE,
        related_name="shopify_snapshots",
    )
    date_start = models.DateField()
    date_end = models.DateField()

    # Summary metrics
    total_orders = models.IntegerField(default=0)
    total_revenue = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    average_order_value = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total_customers = models.IntegerField(default=0)

    # Detailed data stored as JSON
    top_products = models.JSONField(default=list, blank=True)
    # [{"title": "...", "quantity_sold": 10, "revenue": "99.99", "product_id": "123"}, ...]

    daily_orders = models.JSONField(default=list, blank=True)
    # [{"date": "2026-01-01", "orders": 5, "revenue": "250.00"}, ...]

    # Sync metadata
    sync_status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("syncing", "Syncing"),
            ("complete", "Complete"),
            ("failed", "Failed"),
        ],
        default="pending",
    )
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["integration", "-created_at"]),
        ]

    def __str__(self):
        return f"Shopify Snapshot {self.date_start} - {self.date_end} ({self.sync_status})"


class WordPressDataSnapshot(models.Model):
    integration = models.ForeignKey(
        Integration,
        on_delete=models.CASCADE,
        related_name="wordpress_snapshots",
    )
    date_start = models.DateField()
    date_end = models.DateField()

    total_posts = models.IntegerField(default=0)
    total_pages = models.IntegerField(default=0)
    published_posts_30d = models.IntegerField(default=0)
    updated_posts_30d = models.IntegerField(default=0)

    top_posts = models.JSONField(default=list, blank=True)
    # [{"id": 123, "title": "...", "slug": "...", "url": "...", ...}, ...]

    daily_publishing = models.JSONField(default=list, blank=True)
    # [{"date": "2026-01-01", "published_posts": 3}, ...]

    sync_status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("syncing", "Syncing"),
            ("complete", "Complete"),
            ("failed", "Failed"),
        ],
        default="pending",
    )
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["integration", "-created_at"]),
        ]

    def __str__(self):
        return f"WordPress Snapshot {self.date_start} - {self.date_end} ({self.sync_status})"


class WooCommerceDataSnapshot(models.Model):
    integration = models.ForeignKey(
        Integration,
        on_delete=models.CASCADE,
        related_name="woocommerce_snapshots",
    )
    date_start = models.DateField()
    date_end = models.DateField()

    # Summary metrics
    total_orders = models.IntegerField(default=0)
    total_revenue = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    average_order_value = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total_products = models.IntegerField(default=0)
    total_customers = models.IntegerField(default=0)

    # Detailed JSON data
    top_products = models.JSONField(default=list, blank=True)
    # [{"id": 123, "name": "...", "slug": "...", "total_sales": 50, "price": "29.99"}, ...]

    daily_orders = models.JSONField(default=list, blank=True)
    # [{"date": "2026-01-01", "orders": 5, "revenue": "250.00"}, ...]

    sync_status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("syncing", "Syncing"),
            ("complete", "Complete"),
            ("failed", "Failed"),
        ],
        default="pending",
    )
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["integration", "-created_at"]),
        ]

    def __str__(self):
        return f"WooCommerce Snapshot {self.date_start} - {self.date_end} ({self.sync_status})"
