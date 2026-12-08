"""All brands (organizations) across customers, with their latest state."""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Count, OuterRef, Q, Subquery, Sum
from django.utils import timezone

from apps.analyzer.models import AnalysisRun
from apps.integrations.models import Integration
from apps.organizations.models import Organization

SORTS = {
    "created": "-created_at",
    "name": "name",
    "spend": "-spend_30d",
    "runs": "-runs_30d",
    "score": "-latest_score",
}


def list_brands(*, q: str = "", sort: str = "created", page: int = 1, page_size: int = 25) -> dict:
    since = timezone.now() - timedelta(days=30)
    latest = AnalysisRun.objects.filter(organization=OuterRef("pk")).order_by("-created_at")
    qs = Organization.objects.annotate(
        runs_30d=Count("analysis_runs", filter=Q(analysis_runs__created_at__gte=since), distinct=True),
        spend_30d=Sum("analysis_runs__llm_cost_usd", filter=Q(analysis_runs__created_at__gte=since)),
        latest_status=Subquery(latest.values("status")[:1]),
        latest_score=Subquery(latest.values("composite_score")[:1]),
        latest_at=Subquery(latest.values("created_at")[:1]),
    )
    q = q.strip()
    if q:
        qs = qs.filter(
            Q(name__icontains=q) | Q(url__icontains=q) | Q(owner_email__icontains=q) | Q(slug__icontains=q)
        )
    qs = qs.order_by(SORTS.get(sort, SORTS["created"]), "-id")

    total = qs.count()
    start = (page - 1) * page_size
    orgs = list(qs[start : start + page_size])
    ids = [o.id for o in orgs]

    integrations: dict[int, list[str]] = {}
    for org_id, provider in Integration.objects.filter(organization_id__in=ids, is_active=True).values_list(
        "organization_id", "provider"
    ):
        integrations.setdefault(org_id, []).append(provider)

    from apps.growth_agent.models import GrowthProgram

    programs = {
        p["organization_id"]: p
        for p in GrowthProgram.objects.filter(organization_id__in=ids).values(
            "organization_id", "status", "kill_switch"
        )
    }

    results = []
    for org in orgs:
        program = programs.get(org.id)
        results.append(
            {
                "name": org.name,
                "slug": org.slug,
                "url": org.url,
                "platform": org.platform,
                "owner_email": org.owner_email,
                "created_at": org.created_at,
                "runs_30d": org.runs_30d,
                "spend_30d": round(float(org.spend_30d or 0.0), 4),
                "latest_run": (
                    {"status": org.latest_status, "score": org.latest_score, "created_at": org.latest_at}
                    if org.latest_at
                    else None
                ),
                "integrations": sorted(integrations.get(org.id, [])),
                "growth_program": (
                    {"status": program["status"], "kill_switch": program["kill_switch"]} if program else None
                ),
            }
        )
    return {"count": total, "page": page, "page_size": page_size, "results": results}
