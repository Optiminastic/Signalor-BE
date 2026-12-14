"""Everything about one account, for the console's user page."""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.accounts.models import (
    PLAN_LIMITS,
    AccountProfile,
    AgencyMembership,
    InvoiceRecord,
    Subscription,
    UsageLimitOverride,
)
from apps.accounts.subscription_utils import is_free_email, is_internal_email
from apps.analyzer.models import AnalysisRun, AutoFixJob
from apps.integrations.models import Integration
from apps.organizations.models import Organization

from ..services.notes import current_notes
from .auth_directory import get_auth_directory
from .blocks import blocks_for
from .drip import drip_for
from .user_insights import user_insights

WINDOW_DAYS = 30
TIMELINE_LIMIT = 40


def mask_phone(phone: str) -> str:
    """Last two digits only, so the page doesn't show customer numbers to every viewer."""
    digits = [c for c in (phone or "") if c.isdigit()]
    if not digits:
        return ""
    return "•" * max(len(digits) - 2, 4) + "".join(digits[-2:])


def phone_for(email: str) -> str:
    from apps.accounts.models import User

    user = User.objects.filter(email__iexact=email).first()
    return user.phone_number if user else ""


def account_exists(email: str) -> bool:
    """Whether any part of Signalor knows this email (sign-in, billing, brands)."""
    if email in get_auth_directory().all_users():
        return True
    from apps.accounts.models import User

    return (
        Subscription.objects.filter(email__iexact=email).exists()
        or AccountProfile.objects.filter(email__iexact=email).exists()
        or Organization.objects.filter(owner_email__iexact=email).exists()
        or User.objects.filter(email__iexact=email, is_staff=False).exists()
    )


def _subscription(email: str) -> dict | None:
    sub = Subscription.objects.filter(email__iexact=email).first()
    if sub is None:
        return None
    return {
        "plan": sub.plan,
        "plan_label": PLAN_LIMITS.get(sub.plan, PLAN_LIMITS["starter"])["label"],
        "price_gbp": PLAN_LIMITS.get(sub.plan, PLAN_LIMITS["starter"]).get("price_gbp"),
        "status": sub.status,
        "is_active": sub.is_active,
        "current_period_end": sub.current_period_end,
        "currency": sub.currency,
        "created_at": sub.created_at,
        "deactivated_at": sub.deactivated_at,
    }


def _invoices(email: str) -> list[dict]:
    return [
        {
            "created_at": inv.created_at,
            "amount": str(inv.amount),
            "currency": inv.currency,
            "status": inv.status,
            "plan": inv.plan,
        }
        for inv in InvoiceRecord.objects.filter(email__iexact=email).order_by("-created_at")[:24]
    ]


def _brands(email: str) -> list[dict]:
    since = timezone.now() - timedelta(days=WINDOW_DAYS)
    orgs = list(Organization.objects.filter(owner_email__iexact=email).order_by("created_at"))
    ids = [o.id for o in orgs]
    stats = {
        row["organization_id"]: row
        for row in AnalysisRun.objects.filter(organization_id__in=ids)
        .values("organization_id")
        .annotate(
            runs_30d=Count("id", filter=Q(created_at__gte=since)),
            spend_30d=Sum("llm_cost_usd", filter=Q(created_at__gte=since)),
        )
    }
    latest = {}
    for run in AnalysisRun.objects.filter(organization_id__in=ids).order_by("organization_id", "-created_at"):
        latest.setdefault(run.organization_id, run)
    integrations: dict[int, list[str]] = {}
    for org_id, provider in Integration.objects.filter(organization_id__in=ids, is_active=True).values_list(
        "organization_id", "provider"
    ):
        integrations.setdefault(org_id, []).append(provider)

    out = []
    for org in orgs:
        run = latest.get(org.id)
        s = stats.get(org.id, {})
        out.append(
            {
                "name": org.name,
                "slug": org.slug,
                "url": org.url,
                "platform": org.platform,
                "created_at": org.created_at,
                "latest_run": (
                    {
                        "status": run.status,
                        "score": run.composite_score,
                        "created_at": run.created_at,
                        "error": (run.error_message or "")[:300],
                    }
                    if run
                    else None
                ),
                "runs_30d": int(s.get("runs_30d") or 0),
                "spend_30d": round(float(s.get("spend_30d") or 0.0), 4),
                "integrations": sorted(integrations.get(org.id, [])),
            }
        )
    return out


def _timeline(email: str, signed_up_at) -> list[dict]:
    events: list[dict] = []
    if signed_up_at:
        events.append({"at": signed_up_at, "kind": "signup", "text": "Signed up"})
    sub = Subscription.objects.filter(email__iexact=email).first()
    if sub:
        events.append(
            {"at": sub.created_at, "kind": "subscription", "text": f"Subscription created ({sub.plan})"}
        )
        if sub.deactivated_at:
            events.append(
                {"at": sub.deactivated_at, "kind": "subscription", "text": "Subscription deactivated"}
            )
    for inv in InvoiceRecord.objects.filter(email__iexact=email).order_by("-created_at")[:TIMELINE_LIMIT]:
        events.append(
            {
                "at": inv.created_at,
                "kind": "payment",
                "text": f"Payment {inv.amount} {inv.currency.upper()} ({inv.status})",
            }
        )
    for org in Organization.objects.filter(owner_email__iexact=email).order_by("-created_at")[
        :TIMELINE_LIMIT
    ]:
        events.append(
            {"at": org.created_at, "kind": "brand", "text": f"Created brand {org.name or org.slug}"}
        )
    runs = (
        AnalysisRun.objects.filter(email__iexact=email).select_related("organization").order_by("-created_at")
    )
    for run in runs[:TIMELINE_LIMIT]:
        brand = (run.organization.name if run.organization else "") or run.brand_name or run.url
        score = f", score {run.composite_score:.0f}" if run.composite_score is not None else ""
        events.append(
            {"at": run.created_at, "kind": "analysis", "text": f"Analysis {run.status} for {brand}{score}"}
        )
    fixes = AutoFixJob.objects.filter(analysis_run__email__iexact=email).order_by("-created_at")
    for job in fixes[:TIMELINE_LIMIT]:
        events.append(
            {"at": job.created_at, "kind": "autofix", "text": f"Auto-fix {job.fix_type} ({job.status})"}
        )
    for integ in Integration.objects.filter(organization__owner_email__iexact=email).order_by("-created_at")[
        :20
    ]:
        events.append(
            {
                "at": integ.created_at,
                "kind": "integration",
                "text": f"Connected {integ.get_provider_display()}",
            }
        )
    events = [e for e in events if e["at"] is not None]
    events.sort(key=lambda e: e["at"], reverse=True)
    return events[:TIMELINE_LIMIT]


def _team(email: str, account_type: str) -> list[dict]:
    if account_type != "agency":
        return []
    return [
        {"email": m.member_email, "role": m.role, "status": m.status, "created_at": m.created_at}
        for m in AgencyMembership.objects.filter(agency_email__iexact=email).order_by("created_at")
    ]


def _overrides(email: str) -> list[dict]:
    now = timezone.now()
    return [
        {
            "limit_key": o.limit_key,
            "label": o.get_limit_key_display(),
            "value": o.value,
            "reason": o.reason,
            "expires_at": o.expires_at,
            "is_active": o.expires_at is None or o.expires_at > now,
            "created_by": o.created_by_email,
            "created_at": o.created_at,
            "updated_at": o.updated_at,
        }
        for o in UsageLimitOverride.objects.filter(email=email).order_by("limit_key")
    ]


def user_detail(email: str) -> dict:
    directory_user = get_auth_directory().all_users().get(email)
    profile = AccountProfile.objects.filter(email__iexact=email).first()
    from apps.accounts.models import User

    django_user = User.objects.filter(email__iexact=email).first()
    account_type = profile.account_type if profile else "individual"
    # Same rule as the roster: sign-in record first, else the earliest thing we know.
    signed_up_at = directory_user.signed_up_at if directory_user else None
    if signed_up_at is None:
        sub = Subscription.objects.filter(email__iexact=email).first()
        first_org = Organization.objects.filter(owner_email__iexact=email).order_by("created_at").first()
        first_run = AnalysisRun.objects.filter(email__iexact=email).order_by("created_at").first()
        known = [
            t
            for t in (
                sub.created_at if sub else None,
                profile.created_at if profile else None,
                first_org.created_at if first_org else None,
                first_run.created_at if first_run else None,
            )
            if t is not None
        ]
        signed_up_at = min(known) if known else None
    last_run = (
        AnalysisRun.objects.filter(email__iexact=email)
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    last_active = max(
        [t for t in (directory_user.last_session_at if directory_user else None, last_run) if t is not None],
        default=None,
    )
    subscription = _subscription(email)
    spend_total = AnalysisRun.objects.filter(email__iexact=email).aggregate(t=Sum("llm_cost_usd"))["t"] or 0.0

    return {
        "profile": {
            "email": email,
            "name": (directory_user.name if directory_user else "")
            or (f"{django_user.first_name} {django_user.last_name}".strip() if django_user else ""),
            "signed_up_at": signed_up_at,
            "last_active_at": last_active,
            "email_verified": directory_user.email_verified if directory_user else None,
            "account_type": account_type,
            "agency_name": profile.agency_name if profile else "",
            "job_role": profile.role if profile else "",
            # Masked here; the full number needs an audited reveal (UserPhoneView).
            "phone_masked": mask_phone(django_user.phone_number if django_user else ""),
            "is_internal": is_internal_email(email),
            "is_free_email": is_free_email(email),
            "in_sign_in_directory": directory_user is not None,
        },
        "subscription": subscription,
        "invoices": _invoices(email),
        "brands": _brands(email),
        "lifetime_llm_spend_usd": round(float(spend_total), 4),
        "team": _team(email, account_type),
        "overrides": _overrides(email),
        "timeline": _timeline(email, signed_up_at),
        "blocks": blocks_for(email),
        "notes": current_notes(email),
        "insights": user_insights(
            email,
            account_type=account_type,
            subscription=subscription,
            signed_up_at=signed_up_at,
            last_active=last_active,
        ),
        "drip": drip_for(email),
    }
