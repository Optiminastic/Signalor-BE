"""Lead-gen form submissions (Growth lead form, Enterprise contact form) for staff.

Both tables hold client-supplied claims and personal data: only console staff read
them, through the console's authenticated, rate-limited views.
"""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.accounts.models import EnterpriseLead, GrowthLead

KINDS = {"growth": GrowthLead, "enterprise": EnterpriseLead}
WINDOWS = (7, 30, 90)
SEARCH_FIELDS = {
    "growth": ("full_name", "email", "company_name", "website"),
    "enterprise": ("brand_name", "email", "website"),
}


def statuses(kind: str) -> list[dict]:
    return [{"value": v, "label": label} for v, label in KINDS[kind].Status.choices]


def services() -> list[dict]:
    return [{"value": v, "label": label} for v, label in GrowthLead.Service.choices if v != "all"]


def filtered(kind: str, params) -> QuerySet:
    """The kind's leads matching the page's filters, newest first. ``kind`` is validated."""
    model = KINDS[kind]
    qs = model.objects.all()
    status = params.get("status", "")
    if status in model.Status.values:
        qs = qs.filter(status=status)
    service = params.get("service", "")
    if kind == "growth" and service in GrowthLead.Service.values and service != "all":
        qs = qs.filter(Q(service=service) | Q(service=GrowthLead.Service.ALL))
    days = params.get("days", "")
    if days.isdigit() and int(days) in WINDOWS:
        qs = qs.filter(created_at__gte=timezone.now() - timedelta(days=int(days)))
    q = (params.get("q", "") or "").strip()[:200]
    if q:
        match = Q()
        for field in SEARCH_FIELDS[kind]:
            match |= Q(**{f"{field}__icontains": q})
        qs = qs.filter(match)
    return qs.order_by("-created_at", "-id")


def growth_row(lead: GrowthLead) -> dict:
    return {
        "id": lead.id,
        "created_at": lead.created_at,
        "status": lead.status,
        "full_name": lead.full_name,
        "email": lead.email,
        "company_name": lead.company_name,
        "website": lead.website,
        "service": lead.service,
        "services": list(lead.services or []),
        "goals": lead.goals,
    }


def enterprise_row(lead: EnterpriseLead) -> dict:
    return {
        "id": lead.id,
        "created_at": lead.created_at,
        "status": lead.status,
        "brand_name": lead.brand_name,
        "email": lead.email,
        "website": lead.website,
        "prompts_required": lead.prompts_required,
        "brands_count": lead.brands_count,
        "team_size": lead.team_size,
        "support_level": lead.support_level,
        "current_investment": lead.current_investment,
        "preferred_currency": lead.preferred_currency,
        "ai_engines": list(lead.ai_engines or []),
    }


ROW = {"growth": growth_row, "enterprise": enterprise_row}
# The rows' fields, in order (the CSV export's columns).
COLUMNS = {
    "growth": (
        "id",
        "created_at",
        "status",
        "full_name",
        "email",
        "company_name",
        "website",
        "service",
        "services",
        "goals",
    ),
    "enterprise": (
        "id",
        "created_at",
        "status",
        "brand_name",
        "email",
        "website",
        "prompts_required",
        "brands_count",
        "team_size",
        "support_level",
        "current_investment",
        "preferred_currency",
        "ai_engines",
    ),
}


def new_counts() -> dict[str, int]:
    """Leads nobody has handled yet, per form (the sidebar badge)."""
    return {kind: model.objects.filter(status="new").count() for kind, model in KINDS.items()}


def list_leads(kind: str, params, *, page: int, page_size: int) -> dict:
    qs = filtered(kind, params)
    total = qs.count()
    start = (page - 1) * page_size
    return {
        "kind": kind,
        "results": [ROW[kind](lead) for lead in qs[start : start + page_size]],
        "count": total,
        "page": page,
        "page_size": page_size,
        "statuses": statuses(kind),
        "services": services() if kind == "growth" else [],
        "new": new_counts(),
    }
