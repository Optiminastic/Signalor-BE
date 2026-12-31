"""Admin console persistence: the append-only staff audit log."""

from django.db import models


class AuditRecordImmutableError(Exception):
    pass


class _AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AuditRecordImmutableError("Audit log rows cannot be updated.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise AuditRecordImmutableError("Audit log rows cannot be updated.")

    def delete(self):
        raise AuditRecordImmutableError("Audit log rows cannot be deleted.")


class AdminAuditLog(models.Model):
    """One row per staff action or sensitive read in the admin console.

    Insert-only: the app never updates or deletes these rows, and no endpoint
    can. ``target`` is a free-form identifier (an email, an org slug) because
    the console spans several apps' data.
    """

    class Action(models.TextChoices):
        LOGIN = "login", "Signed in"
        LOGIN_FAILED = "login_failed", "Failed sign-in"
        VIEW_USER = "view_user", "Viewed user"
        OVERRIDE_SET = "override_set", "Set usage limit override"
        OVERRIDE_REMOVED = "override_removed", "Removed usage limit override"
        ALERT_ACKNOWLEDGED = "alert_acknowledged", "Acknowledged alert"
        ALERTS_CHECKED = "alerts_checked", "Ran alert checks"
        RUN_STOPPED = "run_stopped", "Stopped a stuck analysis"
        KILL_SWITCH_ENGAGED = "kill_switch_engaged", "Turned on Growth Agent kill switch"
        KILL_SWITCH_RELEASED = "kill_switch_released", "Turned off Growth Agent kill switch"
        RUN_RETRIED = "run_retried", "Retried a stuck analysis"
        EXPORTED = "exported", "Exported data"
        NOTE_ADDED = "note_added", "Added staff note"
        PAYOUT_RECORDED = "payout_recorded", "Recorded partner payout"
        STAFF_INVITED = "staff_invited", "Invited someone to the console"
        INVITE_REVOKED = "invite_revoked", "Cancelled a console invite"
        INVITE_ACCEPTED = "invite_accepted", "Accepted a console invite"
        ACCESS_REMOVED = "access_removed", "Removed console access"
        LEAD_STATUS_CHANGED = "lead_status_changed", "Changed a lead's status"
        BACKLINK_REQUEST_STATUS_CHANGED = (
            "backlink_request_status_changed",
            "Changed a backlink request's status",
        )
        CREDITS_ADJUSTED = "credits_adjusted", "Adjusted an account's credits"
        PHONE_REVEALED = "phone_revealed", "Revealed a customer's phone number"
        ACCOUNT_DELETED = "account_deleted", "Deleted a customer account"

    actor_email = models.EmailField(blank=True, default="", db_index=True)
    action = models.CharField(max_length=32, choices=Action.choices, db_index=True)
    target = models.CharField(max_length=255, blank=True, default="", db_index=True)
    detail = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        db_table = "admin_console_audit_log"
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AuditRecordImmutableError("Audit log rows cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AuditRecordImmutableError("Audit log rows cannot be deleted.")

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.actor_email} {self.action} {self.target}"


class DailyMetric(models.Model):
    """One row per UTC day of business metrics, written by the nightly job.

    Two kinds of field:

    * **Flows** (sign-ups, analyses, spend, revenue on that day) come from raw
      tables and can be recomputed for any past day; re-running the job
      overwrites them.
    * **Point-in-time** values (customers, paying, MRR) can only be read on the
      night itself. A backfill leaves them null rather than guessing.
    """

    date = models.DateField(unique=True)

    signups = models.PositiveIntegerField(default=0)
    new_brands = models.PositiveIntegerField(default=0)
    analyses = models.PositiveIntegerField(default=0)
    analyses_failed = models.PositiveIntegerField(default=0)
    autofixes = models.PositiveIntegerField(default=0)
    new_paid = models.PositiveIntegerField(default=0)
    cancellations = models.PositiveIntegerField(default=0)
    llm_cost_usd = models.FloatField(default=0.0)
    signals_cost_usd = models.FloatField(default=0.0)
    revenue_gbp = models.FloatField(default=0.0)
    revenue_unconverted = models.PositiveIntegerField(default=0)

    total_customers = models.PositiveIntegerField(null=True, blank=True)
    paying_customers = models.PositiveIntegerField(null=True, blank=True)
    active_7d = models.PositiveIntegerField(null=True, blank=True)
    past_due = models.PositiveIntegerField(null=True, blank=True)
    estimated_mrr_gbp = models.FloatField(null=True, blank=True)
    paying_by_plan = models.JSONField(null=True, blank=True)

    computed_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "admin_console_daily_metric"
        ordering = ["-date"]

    def __str__(self):
        return f"metrics {self.date}"


class AdminAlert(models.Model):
    """Something staff should look at, raised by ``services.alerts.evaluate``.

    One open row per ``key`` (a stable name for the condition, e.g.
    ``provider:dataforseo``). The checker refreshes ``last_seen_at`` while the
    condition holds and sets ``resolved_at`` when it clears; a later recurrence
    opens a new row, so history is kept.
    """

    class Severity(models.TextChoices):
        CRITICAL = "critical", "Critical"
        WARNING = "warning", "Warning"
        INFO = "info", "Info"

    key = models.CharField(max_length=120, db_index=True)
    kind = models.CharField(max_length=40)
    severity = models.CharField(max_length=10, choices=Severity.choices, default=Severity.WARNING)
    title = models.CharField(max_length=200)
    detail = models.TextField(blank=True, default="")
    link = models.CharField(max_length=300, blank=True, default="")  # console path, e.g. /providers
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True, db_index=True)
    acknowledged_by = models.EmailField(blank=True, default="")
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "admin_console_alert"
        ordering = ["-first_seen_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["key"],
                condition=models.Q(resolved_at__isnull=True),
                name="admin_alert_one_open_per_key",
            )
        ]

    def __str__(self):
        return f"{self.severity}: {self.title}"


class StaffNote(models.Model):
    """A staff note on a customer account. Append-only: an edit is a new row
    pointing at the one it replaces, so support history is never lost."""

    email = models.EmailField(db_index=True)
    body = models.TextField()
    author_email = models.EmailField()
    replaces = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="replaced_by"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        db_table = "admin_console_staff_note"
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if self.pk:
            raise AuditRecordImmutableError(
                "Staff notes are append-only; add a new note that replaces this one."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AuditRecordImmutableError("Staff notes are append-only.")


class AIUsageEvent(models.Model):
    """One LLM call, metered for the console's AI usage page (core.llm.usage).

    Append-only, so there is no ``updated_at``. Holds no prompt or response
    text: only who it was for, what for, and what it cost. ``email`` is empty
    when a call was tied to no account (background or system work).
    """

    created_at = models.DateTimeField(db_index=True)
    email = models.CharField(max_length=254, blank=True, default="")
    run_id = models.BigIntegerField(null=True, blank=True)
    feature = models.CharField(max_length=32, default="other")
    purpose = models.CharField(max_length=128, blank=True, default="")
    model = models.CharField(max_length=96, blank=True, default="")
    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    cached_tokens = models.PositiveIntegerField(default=0)
    cost_usd = models.FloatField(default=0.0)
    duration_ms = models.PositiveIntegerField(default=0)
    ok = models.BooleanField(default=True)
    web_search = models.BooleanField(default=False)

    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        db_table = "admin_console_ai_usage_event"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["email", "created_at"], name="ai_usage_email_time_idx"),
            models.Index(fields=["run_id"], name="ai_usage_run_idx"),
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            raise AuditRecordImmutableError("AI usage events are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AuditRecordImmutableError("AI usage events are append-only.")


class StaffInvite(models.Model):
    """An invitation to the admin console. Single-use and time-limited.

    Only a SHA-256 of the token is stored: the link is shown once to the
    inviter (and emailed), so a database read can't be turned into access.
    """

    class Role(models.TextChoices):
        STAFF = "staff", "Staff"
        ADMIN = "admin", "Admin"

    email = models.EmailField(db_index=True)
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.STAFF)
    token_hash = models.CharField(max_length=64, unique=True)
    invited_by = models.EmailField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.EmailField(blank=True, default="")

    class Meta:
        db_table = "admin_console_staff_invite"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.email} ({self.role})"


from .vendor_models import VendorActivity, VendorContact, VendorWorkItem, VendorWorkRequest  # noqa: E402, F401
