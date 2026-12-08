"""The few things staff can change from the console. Each is narrow, checked
on the server against the current state, needs a reason, and is audited.

* ``stop_stuck_run``: an analysis that has been silent for hours will never
  finish (the worker died); mark it failed so the customer can re-run. Only
  runs past ``STOP_AFTER`` with no progress qualify; a live run cannot be hit.
* ``retry_stuck_run``: the same stuck run is closed and a fresh one started
  with the same settings, through the same gates as the customer's own Start
  (one run per brand, plan limit, AI budget). Never resumes a half-run.
* ``engage_kill_switch`` / ``release_kill_switch``: stop or resume a brand's
  Growth Agent. Release is refused while the brand has an unresolved safety
  change; it sends nothing itself, queued actions still pass every gate.
* ``record_partner_payout``: mark a partner's locked commissions paid for a
  transfer made outside Signalor, the same rule as Django admin's "Payouts due".
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.analyzer.models import AnalysisRun
from apps.growth_agent.models import GrowthProgram
from shared.exceptions import NotFoundError, ValidationError

from . import audit

STOP_AFTER = timedelta(hours=2)
IN_FLIGHT = ("pending", "crawling", "analyzing", "scoring")
CUSTOMER_MESSAGE = (
    "This analysis stopped making progress and was closed by Signalor support. "
    "Please run it again; you were not charged for the unfinished part."
)


def clean_reason(reason: str) -> str:
    reason = (reason or "").strip()
    if not 3 <= len(reason) <= 500:
        raise ValidationError("Give a reason (3 to 500 characters); it is saved in the audit log.")
    return reason


def stop_stuck_run(slug: str, *, reason: str, actor_email: str, request=None) -> dict:
    reason = clean_reason(reason)
    cutoff = timezone.now() - STOP_AFTER
    with transaction.atomic():
        run = (
            AnalysisRun.objects.select_for_update()
            .filter(slug=slug)
            .only("id", "slug", "status", "email", "updated_at", "created_at", "error_message")
            .first()
        )
        if run is None:
            raise NotFoundError("No analysis with that id.")
        if run.status not in IN_FLIGHT:
            raise ValidationError(f"This analysis already finished ({run.status}).")
        if run.updated_at >= cutoff:
            raise ValidationError("This analysis made progress in the last 2 hours, so it may still finish.")
        before = run.status
        run.status = AnalysisRun.Status.FAILED
        run.error_message = CUSTOMER_MESSAGE
        run.save(update_fields=["status", "error_message", "updated_at"])
    audit.record(
        actor_email=actor_email,
        action="run_stopped",
        target=run.email or slug,
        detail={"run": slug, "previous_status": before, "reason": reason},
        request=request,
    )
    return {"slug": slug, "status": "failed"}


def engage_kill_switch(org_slug: str, *, reason: str, actor_email: str, request=None) -> dict:
    reason = clean_reason(reason)
    with transaction.atomic():
        program = (
            GrowthProgram.objects.select_for_update()
            .select_related("organization")
            .filter(organization__slug=org_slug)
            .first()
        )
        if program is None:
            raise NotFoundError("That brand has no Growth Agent programme.")
        if program.kill_switch:
            raise ValidationError("The kill switch is already on.")
        program.kill_switch = True
        program.save(update_fields=["kill_switch", "updated_at"])
    audit.record(
        actor_email=actor_email,
        action="kill_switch_engaged",
        target=program.organization.owner_email,
        detail={"brand": org_slug, "brand_name": program.organization.name, "reason": reason},
        request=request,
    )
    return {"slug": org_slug, "kill_switch": True}


RETRY_MESSAGE = "This analysis stopped making progress, so Signalor support started a fresh one for you."


def _lock_stuck(slug: str) -> AnalysisRun:
    run = AnalysisRun.objects.select_for_update().filter(slug=slug).first()
    if run is None:
        raise NotFoundError("No analysis with that id.")
    if run.status not in IN_FLIGHT:
        raise ValidationError(f"This analysis already finished ({run.status}).")
    if run.updated_at >= timezone.now() - STOP_AFTER:
        raise ValidationError("This analysis made progress in the last 2 hours, so it may still finish.")
    return run


def retry_stuck_run(slug: str, *, reason: str, actor_email: str, request=None) -> dict:
    from apps.accounts.subscription_utils import analysis_count_limit_reached
    from apps.analyzer.services.llm_spend import check_budget
    from apps.analyzer.tasks import start_analysis_task

    reason = clean_reason(reason)
    with transaction.atomic():
        run = _lock_stuck(slug)
        org = run.organization
        if org is not None:
            # One run per brand: another live run (not this one) wins.
            other = AnalysisRun.objects.filter(organization=org, status__in=IN_FLIGHT).exclude(pk=run.pk)
            if other.filter(updated_at__gte=timezone.now() - STOP_AFTER).exists():
                raise ValidationError("Another analysis is already running for this brand.")
        if run.email:
            budget = check_budget(run.email)
            if not budget.allowed:
                raise ValidationError(
                    f"The customer has used their AI budget (${budget.spent_usd:.2f} of ${budget.limit_usd:.2f}). "
                    "Stop this run instead, or raise their budget with an override first."
                )
        # The stuck run counts toward the monthly cap; it is closed below, so it
        # must not block its own replacement.
        before = run.status
        run.status = AnalysisRun.Status.FAILED
        run.error_message = RETRY_MESSAGE
        run.save(update_fields=["status", "error_message", "updated_at"])
        if org is not None:
            # __wrapped__: a staff retry is not a customer hitting the limit.
            reached, message = analysis_count_limit_reached.__wrapped__(run.email, org)
            if reached:
                raise ValidationError(f"{message} Add an analyses override first, or stop this run.")
        fresh = AnalysisRun.objects.create(
            organization=org,
            url=run.url,
            brand_name=run.brand_name,
            country=run.country,
            email=run.email,
            run_type=run.run_type,
            status=AnalysisRun.Status.PENDING,
            onboarding_prompts=list(run.onboarding_prompts or []),
            storefront_password=run.storefront_password,
        )
        transaction.on_commit(lambda: start_analysis_task(fresh.id))
    audit.record(
        actor_email=actor_email,
        action="run_retried",
        target=run.email or slug,
        detail={"run": slug, "new_run": fresh.slug, "previous_status": before, "reason": reason},
        request=request,
    )
    return {"slug": slug, "status": "failed", "new_run": fresh.slug}


def release_kill_switch(org_slug: str, *, reason: str, actor_email: str, actor_id: int, request=None) -> dict:
    from apps.growth_agent.models import GrowthAction
    from apps.growth_agent.services.control import safety

    reason = clean_reason(reason)
    with transaction.atomic():
        program = (
            GrowthProgram.objects.select_for_update()
            .select_related("organization")
            .filter(organization__slug=org_slug)
            .first()
        )
        if program is None:
            raise NotFoundError("That brand has no Growth Agent programme.")
        if not program.kill_switch:
            raise ValidationError("The kill switch is already off.")
        if safety.blocked(program.organization_id):
            raise ValidationError(
                "This brand has an unresolved safety change (ownership or a connector changed from outside the app). "
                "It must be reviewed before the Growth Agent can resume."
            )
        safety.set_actor(f"admin:{actor_id}")
        program.kill_switch = False
        program.save(update_fields=["kill_switch", "updated_at"])
        approved = GrowthAction.objects.filter(
            organization_id=program.organization_id, state="approved"
        ).count()
    audit.record(
        actor_email=actor_email,
        action="kill_switch_released",
        target=program.organization.owner_email,
        detail={
            "brand": org_slug,
            "brand_name": program.organization.name,
            "reason": reason,
            "approved_actions_waiting": approved,
        },
        request=request,
    )
    return {"slug": org_slug, "kill_switch": False, "approved_actions_waiting": approved}


def record_partner_payout(
    partner_code: str, currency: str, *, reference: str, reason: str, actor_email: str, request=None
) -> dict:
    from datetime import timedelta as _td

    from apps.partners.models import Partner, PartnerCommission, PartnerPayout
    from apps.partners.views import COMMISSION_LOCK_WINDOW_DAYS

    reason = clean_reason(reason)
    reference = (reference or "").strip()
    if not 3 <= len(reference) <= 255:
        raise ValidationError("Give the transfer reference (3 to 255 characters), e.g. the bank or Wise id.")
    currency = (currency or "").strip().upper()
    cutoff = timezone.now() - _td(days=COMMISSION_LOCK_WINDOW_DAYS)
    with transaction.atomic():
        partner = Partner.objects.filter(code=partner_code).first()
        if partner is None:
            raise NotFoundError("No partner with that code.")
        commissions = list(
            PartnerCommission.objects.select_for_update().filter(
                partner=partner,
                currency__iexact=currency,
                status=PartnerCommission.Status.PENDING,
                created_at__lt=cutoff,
            )
        )
        if not commissions:
            raise ValidationError(
                "Nothing is due for this partner in that currency (commissions unlock after 30 days)."
            )
        total = sum((c.commission_amount for c in commissions), start=Decimal("0"))
        payout = PartnerPayout.objects.create(
            partner=partner,
            amount=total,
            currency=commissions[0].currency,
            method=partner.payout_method,
            reference=reference,
            paid_at=timezone.now(),
            notes=f"Recorded in the staff console by {actor_email}: {reason}. {len(commissions)} commission(s).",
        )
        PartnerCommission.objects.filter(
            pk__in=[c.pk for c in commissions], status=PartnerCommission.Status.PENDING
        ).update(status=PartnerCommission.Status.PAID, payout=payout, updated_at=timezone.now())
    audit.record(
        actor_email=actor_email,
        action="payout_recorded",
        target=partner.code,
        detail={
            "amount": str(total),
            "currency": payout.currency,
            "commissions": len(commissions),
            "reference": reference,
            "reason": reason,
        },
        request=request,
    )
    return {
        "partner": partner.code,
        "amount": str(total),
        "currency": payout.currency,
        "commissions": len(commissions),
    }
