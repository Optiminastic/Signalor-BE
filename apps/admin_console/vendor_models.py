"""Vendor work requests: we ask a backlink vendor for the live links of their orders.

The vendor opens a private link (no login), fills in one row per order, and staff review
each row. ``VendorActivity`` is the vendor's permanent, insert-only log.
"""

from django.db import models

from .models import AuditRecordImmutableError, _AppendOnlyQuerySet


class VendorContact(models.Model):
    """Who receives a vendor's work requests by email."""

    provider = models.OneToOneField(
        "analyzer.BacklinkProvider", on_delete=models.CASCADE, related_name="console_contact"
    )
    email = models.EmailField(blank=True, default="")
    updated_by = models.EmailField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)


class VendorWorkRequest(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"
        CANCELLED = "cancelled", "Cancelled"

    provider = models.ForeignKey(
        "analyzer.BacklinkProvider", on_delete=models.PROTECT, related_name="work_requests"
    )
    # sha256 of the link's secret; the secret itself is only ever shown once, to staff.
    token_hash = models.CharField(max_length=64, unique=True)
    message = models.TextField(max_length=2000, blank=True, default="")
    due_on = models.DateField(null=True, blank=True)
    contact_email = models.EmailField(blank=True, default="")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN, db_index=True)
    created_by = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    expires_at = models.DateTimeField()
    first_opened_at = models.DateTimeField(null=True, blank=True)
    last_opened_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["provider", "status"])]


class VendorWorkItem(models.Model):
    """One order inside a request: what the vendor reports, our link check, and staff review."""

    class VendorStatus(models.TextChoices):
        NOT_STARTED = "", "Not started"
        IN_PROGRESS = "in_progress", "In progress"
        PUBLISHED = "published", "Published"
        CANNOT_DO = "cannot_do", "Can't do"

    class CheckStatus(models.TextChoices):
        NOT_CHECKED = "not_checked", "Not checked"
        CHECKING = "checking", "Checking"
        FOUND = "found", "Link found"
        WRONG_REL = "wrong_rel", "Link found, wrong type"
        NOT_FOUND = "not_found", "Link not found"
        ERROR = "error", "Couldn't open the page"

    class Review(models.TextChoices):
        PENDING = "pending", "Waiting for review"
        APPROVED = "approved", "Approved"
        SENT_BACK = "sent_back", "Sent back"

    request = models.ForeignKey(VendorWorkRequest, on_delete=models.CASCADE, related_name="items")
    order = models.ForeignKey(
        "analyzer.BacklinkOrder", on_delete=models.PROTECT, related_name="vendor_work_items"
    )
    vendor_status = models.CharField(max_length=12, choices=VendorStatus.choices, blank=True, default="")
    live_url = models.URLField(max_length=2048, blank=True, default="")
    published_on = models.DateField(null=True, blank=True)
    vendor_note = models.TextField(max_length=1000, blank=True, default="")
    check_status = models.CharField(
        max_length=12, choices=CheckStatus.choices, default=CheckStatus.NOT_CHECKED
    )
    check_detail = models.CharField(max_length=300, blank=True, default="")
    checked_at = models.DateTimeField(null=True, blank=True)
    review = models.CharField(max_length=12, choices=Review.choices, default=Review.PENDING)
    review_note = models.TextField(max_length=1000, blank=True, default="")
    reviewed_by = models.EmailField(blank=True, default="")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    vendor_updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["request", "order"], name="vendor_item_once_per_request")
        ]


class VendorActivity(models.Model):
    """Everything that happened with a vendor's requests. Insert-only, like the staff audit log."""

    class Actor(models.TextChoices):
        VENDOR = "vendor", "Vendor"
        STAFF = "staff", "Staff"
        SYSTEM = "system", "System"

    class Action(models.TextChoices):
        REQUEST_SENT = "request_sent", "Created a work request"
        EMAIL_SENT = "email_sent", "Emailed the request"
        EMAIL_FAILED = "email_failed", "Email couldn't be sent"
        NEW_LINK = "new_link", "Made a new link (old one stopped working)"
        LINK_OPENED = "link_opened", "Opened the request"
        ITEM_UPDATED = "item_updated", "Updated a row"
        LINK_CHECKED = "link_checked", "Checked a submitted link"
        ITEM_APPROVED = "item_approved", "Approved a row"
        ITEM_SENT_BACK = "item_sent_back", "Sent a row back"
        REQUEST_CLOSED = "request_closed", "Request closed"
        REQUEST_CANCELLED = "request_cancelled", "Cancelled the request"
        CONTACT_CHANGED = "contact_changed", "Changed the contact email"

    provider = models.ForeignKey(
        "analyzer.BacklinkProvider", on_delete=models.PROTECT, related_name="vendor_activity"
    )
    request = models.ForeignKey(
        VendorWorkRequest, on_delete=models.PROTECT, null=True, blank=True, related_name="activity"
    )
    item = models.ForeignKey(
        VendorWorkItem, on_delete=models.PROTECT, null=True, blank=True, related_name="activity"
    )
    actor = models.CharField(max_length=8, choices=Actor.choices)
    actor_email = models.EmailField(blank=True, default="")
    action = models.CharField(max_length=24, choices=Action.choices, db_index=True)
    detail = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["provider", "-created_at"])]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AuditRecordImmutableError("Vendor activity rows cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AuditRecordImmutableError("Vendor activity rows cannot be deleted.")
