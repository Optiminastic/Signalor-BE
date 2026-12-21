"""The white-label monthly report (QBR): one PDF an agency can send to its client.

Built only from numbers the dashboard already shows: the Overview KPIs for the last
30 days against the 30 before, the leaderboard, and the Plan deliverables that went
live in the period. Nothing here is estimated.
"""

from __future__ import annotations

from io import BytesIO

from django.template.loader import render_to_string
from django.utils import timezone

from ..models import PlanDeliverable
from .prompt_kpis import DEFAULT_DAYS, prompt_kpis, window_for_days

# KPI key in prompt_kpis() -> the label printed on the report.
KPI_ROWS = (
    ("ai_visibility", "AI visibility"),
    ("share_of_voice", "Share of voice"),
    ("citation_share", "Citation share"),
    ("sentiment", "Sentiment"),
)
LEADERBOARD_ROWS = 6
LIVE_STATUSES = (PlanDeliverable.Status.LIVE_TRACKING, PlanDeliverable.Status.IMPACT_VERIFIED)
NEXT_STEP_ROWS = 6
BRAND_NAME_MAX = 80


def _kpi_rows(kpis: dict) -> list[dict]:
    rows = []
    for key, label in KPI_ROWS:
        kpi = kpis.get(key) or {}
        rows.append(
            {
                "label": label,
                "value": kpi.get("value"),
                "unit": kpi.get("unit", ""),
                "change": kpi.get("change"),
            }
        )
    return rows


def _went_live(run, window) -> list[PlanDeliverable]:
    return list(
        PlanDeliverable.objects.filter(
            organization_id=run.organization_id,
            deleted_at__isnull=True,
            status__in=LIVE_STATUSES,
            live_at__gte=window.start,
            live_at__lte=window.end,
        ).order_by("-live_at")
    )


def _next_steps(run) -> list[PlanDeliverable]:
    """What is still to ship: everything not yet live, oldest first."""
    return list(
        PlanDeliverable.objects.filter(organization_id=run.organization_id, deleted_at__isnull=True)
        .exclude(status__in=LIVE_STATUSES)
        .order_by("created_at")[:NEXT_STEP_ROWS]
    )


def clean_prepared_by(value: str | None) -> str:
    """The name printed in the report header: the agency's own, trimmed and length-capped."""
    return " ".join((value or "").split())[:BRAND_NAME_MAX]


def build_context(run, prepared_by: str = "") -> dict:
    window = window_for_days(DEFAULT_DAYS)
    kpis = prompt_kpis(run, window)
    return {
        "brand": run.brand_name or run.url,
        "site": run.url,
        "prepared_by": clean_prepared_by(prepared_by),
        "generated": timezone.now(),
        "period_start": window.start,
        "period_end": window.end,
        "kpis": _kpi_rows(kpis),
        "answers": kpis["answers"]["current"],
        "leaderboard": (kpis.get("leaderboard") or [])[:LEADERBOARD_ROWS],
        "went_live": _went_live(run, window),
        "next_steps": _next_steps(run),
    }


def render_pdf(context: dict) -> bytes:
    from xhtml2pdf import pisa

    html = render_to_string("analyzer/qbr_report.html", context)
    buffer = BytesIO()
    status = pisa.CreatePDF(html, dest=buffer, encoding="utf-8")
    if status.err:
        raise RuntimeError("QBR PDF generation failed.")
    return buffer.getvalue()
