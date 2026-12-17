"""The Plan tab: deliverables on a 30-60-90 day roadmap (.planning/specs/plan-tab.md).

v1 builds deliverables from the brand's real Actions (one per Action); Share and
Verify stamp the dates the forecast is computed from. Data belongs to the
organization, not to a single analysis."""

from django.db import models

from apps.organizations.models import Organization

from .tasks import UserAction


class PlanDeliverable(models.Model):
    class Pillar(models.TextChoices):
        TECHNICAL = "technical", "Technical"
        CONTENT = "content", "Content"
        SCHEMA = "schema", "Schema"
        OFF_PAGE = "off_page", "Off-Page"

    class Owner(models.TextChoices):
        AGENCY = "agency", "Agency"
        CLIENT_DEV = "client_dev", "Client Dev"
        CLIENT_CONTENT = "client_content", "Client Content"

    class Status(models.TextChoices):
        READY_TO_SHARE = "ready_to_share", "Ready to Share"
        AWAITING_CLIENT = "awaiting_client", "Awaiting Client"
        LIVE_TRACKING = "live_tracking", "Live - Tracking"
        IMPACT_VERIFIED = "impact_verified", "Impact Verified"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="plan_deliverables")
    title = models.CharField(max_length=255)
    pillar = models.CharField(max_length=20, choices=Pillar.choices)
    owner = models.CharField(max_length=20, choices=Owner.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.READY_TO_SHARE)
    shared_at = models.DateTimeField(null=True, blank=True)
    live_at = models.DateTimeField(null=True, blank=True)
    live_check_message = models.TextField(blank=True, default="")
    live_checked_at = models.DateTimeField(null=True, blank=True)
    impact_points = models.FloatField(null=True, blank=True)  # measured AI-visibility change
    impact_measured_at = models.DateTimeField(null=True, blank=True)
    agency_responsibility = models.CharField(max_length=300, blank=True, default="")
    client_responsibility = models.CharField(max_length=300, blank=True, default="")
    created_by_email = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["organization", "status"], name="plan_deliv_org_status_idx"),
            models.Index(fields=["organization", "pillar"], name="plan_deliv_org_pillar_idx"),
        ]

    def __str__(self):
        return f"PlanDeliverable {self.pk} {self.title[:40]} ({self.status})"


class PlanDeliverableAction(models.Model):
    deliverable = models.ForeignKey(PlanDeliverable, on_delete=models.CASCADE, related_name="action_links")
    user_action = models.ForeignKey(UserAction, on_delete=models.CASCADE, related_name="plan_links")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["deliverable", "user_action"], name="uniq_plan_deliverable_action"
            )
        ]

    def __str__(self):
        return f"PlanDeliverableAction {self.deliverable_id}->{self.user_action_id}"


class BrandSow(models.Model):
    """The brand's Master SOW sheet settings: its size tier and the agency's edits to
    the template's editable cells (quantity, SLA). One per brand, shared by its team."""

    class Tier(models.TextChoices):
        STARTER = "starter", "Starter"
        GROWTH = "growth", "Growth"
        ENTERPRISE = "enterprise", "Enterprise"

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="master_sow")
    tier = models.CharField(max_length=20, choices=Tier.choices, default=Tier.GROWTH)
    # {activity_id: {"qty": str, "sla": str}}; template ids live in the website.
    edits = models.JSONField(default=dict, blank=True)
    # When the brand's Plan was started from the 30 SOW activities; null for a brand that
    # planned for itself. Marks the plan as SOW-led so audit findings stop adding rows to it.
    plan_seeded_at = models.DateTimeField(null=True, blank=True)
    updated_by = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Master SOW for org {self.organization_id} ({self.tier})"
