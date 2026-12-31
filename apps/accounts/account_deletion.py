"""Deleting a customer account for good. One routine for both callers: the customer's own
"delete my account" and the admin console, so the staff-account rule can't differ."""

from __future__ import annotations

import hashlib

from django.db import models, transaction


def delete_account_data(email: str) -> dict[str, int]:
    """Delete everything stored for ``email`` (lowercase); returns how much of each was removed.

    All or nothing. A staff member keeps their console account (admin.signalor.ai) and
    password. Raises ``OrganizationDeletionBlocked`` when a brand can't be deleted yet.
    """
    from apps.analyzer.models import AnalysisRun
    from apps.organizations.models import Organization
    from apps.partners.models import Partner, PartnerAttribution, PartnerCommission, PartnerPayout
    from apps.referrals.models import Referral, ReferralCode, ReferralReward
    from apps.visibility.models import VisibilityCheck

    from .models import AccountProfile, AgencyMembership, DeletionCode, InvoiceRecord, Subscription, User

    # Stable anonymized email for financial-trail rows (Partner.email is
    # unique, so we need a deterministic non-colliding placeholder).
    anon_suffix = hashlib.sha256(email.encode()).hexdigest()[:12]
    anon_email = f"deleted+{anon_suffix}@signalor.local"

    counts: dict[str, int] = {}

    with transaction.atomic():
        # PartnerCommission referee_email — anonymize (preserve commission ledger)
        counts["partner_commissions_anonymized"] = PartnerCommission.objects.filter(
            referee_email=email
        ).update(referee_email=anon_email)

        counts["partner_attributions"], _ = PartnerAttribution.objects.filter(email=email).delete()

        # If user is a Partner: anonymize when a financial trail exists
        # (commissions or payouts both PROTECT the Partner and would block a
        # hard delete), else hard-delete.
        try:
            partner = Partner.objects.get(email=email)
            has_ledger = (
                PartnerCommission.objects.filter(partner=partner).exists()
                or PartnerPayout.objects.filter(partner=partner).exists()
            )
            if has_ledger:
                partner.email = anon_email
                partner.status = Partner.Status.TERMINATED
                partner.save(update_fields=["email", "status"])
                counts["partner_anonymized"] = 1
            else:
                partner.delete()
                counts["partner_deleted"] = 1
        except Partner.DoesNotExist:
            pass

        counts["referrals"], _ = Referral.objects.filter(
            models.Q(referrer_email=email) | models.Q(referee_email=email)
        ).delete()
        counts["referral_codes"], _ = ReferralCode.objects.filter(owner_email=email).delete()
        counts["referral_rewards"], _ = ReferralReward.objects.filter(referrer_email=email).delete()

        counts["visibility_checks"], _ = VisibilityCheck.objects.filter(email=email).delete()

        # GitHub agent rows — delete through the ORM *before* their org/run
        # so a stale DB-level FK constraint on github_agent_* (observed as an
        # IntegrityError in this environment) can't block the org/run cascade.
        from apps.github_agent.models import (  # noqa: PLC0415
            GithubFixJob,
            GithubInstallation,
        )

        counts["github_fix_jobs"], _ = GithubFixJob.objects.filter(
            models.Q(analysis_run__email=email) | models.Q(installation__organization__owner_email=email)
        ).delete()
        counts["github_installations"], _ = GithubInstallation.objects.filter(
            organization__owner_email=email
        ).delete()

        # Analysis runs cascade to PromptTrack, Recommendation, Competitor,
        # AutoFixJob, SchemaWatch, RankAudit, ChatMessage, etc.
        counts["analysis_runs"], _ = AnalysisRun.objects.filter(email=email).delete()

        # Organizations cascade to Integration, ApiKey, Webhook,
        # public_api_usage, scheduled analyses, etc.
        counts["organizations"], _ = Organization.objects.filter(owner_email=email).delete()

        counts["invoice_records"], _ = InvoiceRecord.objects.filter(email=email).delete()

        # filter().delete() (not .get()) — a duplicate subscription row would
        # otherwise raise MultipleObjectsReturned and roll back the whole delete.
        counts["subscription"], _ = Subscription.objects.filter(email=email).delete()

        # Email-keyed identity rows (no FK, so they don't block — but leaving
        # them orphans the account's profile and any agency memberships,
        # including teams this owner ran).
        counts["account_profile"], _ = AccountProfile.objects.filter(email=email).delete()
        counts["deletion_codes"], _ = DeletionCode.objects.filter(email=email).delete()
        counts["agency_memberships"], _ = AgencyMembership.objects.filter(
            models.Q(agency_email=email) | models.Q(member_email=email)
        ).delete()

        # A staff member's console access (admin.signalor.ai) lives on this same
        # row, because there is one User per email. Deleting the customer account
        # must not delete the console account: clear the customer-side fields and
        # keep the row, with its staff flag and password.
        counts["staff_account_kept"] = User.objects.filter(email__iexact=email, is_staff=True).update(
            profile_photo_key="", phone_number="", has_seen_product_tour=False
        )
        # Everyone else: the User row itself — without this the account silently
        # restores on next sign-in. This was the original bug.
        counts["user"], _ = User.objects.filter(email=email, is_staff=False).delete()
    return counts
