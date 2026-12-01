"""Per-analysis visibility helpers and AI traffic.

The Overview KPIs themselves are computed from the live prompt-tracking data in
services/prompt_kpis.py (the single source of truth, with date range and engine
filters). This module keeps:
- per-analysis AI visibility (brand_visibility, player_visibility) for history,
  rankings and projections;
- AI traffic: GA4 referral sessions from the AI answer engines, "connect" when
  Google Analytics is not linked;
- answer_kpis: a thin wrapper over prompt_kpis for the last 30 days."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from apps.integrations.models import GADataSnapshot, Integration

from ..models import AnalysisRun
from .answer_metrics import visibility_matrix

GA_SYNC_COMPLETE = "complete"  # GADataSnapshot.sync_status


def _round(x: float) -> float:
    """Half-up to one decimal, like the dashboard (Python's round() takes 1.25 to 1.2)."""
    return float(Decimal(str(x)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _row_visibility(row: dict) -> float:
    cells = list(row["cells"].values())
    return sum(cells) / len(cells) if cells else 0.0


def visibility_and_sov(run: AnalysisRun) -> tuple[float | None, float | None]:
    matrix = visibility_matrix(run)
    if not matrix["engines"]:
        return None, None
    brand = next(r for r in matrix["rows"] if r["is_brand"])
    visibility = _row_visibility(brand)
    total = sum(_row_visibility(r) for r in matrix["rows"])
    sov = visibility / total * 100 if total > 0 else None
    return _round(visibility), _round(sov) if sov is not None else None


def brand_visibility(run: AnalysisRun) -> float | None:
    """The brand's AI visibility (0-100) for one analysis; None when it has no answers."""
    return visibility_and_sov(run)[0]


def player_visibility(run: AnalysisRun) -> list[dict]:
    """AI visibility of the brand and each competitor on the same basis (matrix row means),
    so they can be ranked against each other. Empty when the analysis has no answers."""
    matrix = visibility_matrix(run)
    if not matrix["engines"]:
        return []
    return [
        {
            "name": r["name"],
            "domain": r["domain"],
            "is_brand": r["is_brand"],
            "visibility": _round(_row_visibility(r)),
        }
        for r in matrix["rows"]
    ]


def brand_runs(run: AnalysisRun):
    """The brand's completed analyses (by organization, else by email), oldest first."""
    if run.organization_id:
        qs = AnalysisRun.objects.filter(organization_id=run.organization_id)
    elif run.email:
        qs = AnalysisRun.objects.filter(email=run.email)
    else:
        qs = AnalysisRun.objects.filter(pk=run.pk)
    return qs.filter(status=AnalysisRun.Status.COMPLETE).order_by("created_at")


def previous_run(run: AnalysisRun) -> AnalysisRun | None:
    """The brand's completed analysis before this one."""
    if run.organization_id is None:
        return None
    return (
        AnalysisRun.objects.filter(
            organization_id=run.organization_id,
            status=AnalysisRun.Status.COMPLETE,
            created_at__lt=run.created_at,
        )
        .order_by("-created_at")
        .first()
    )


# AI answer engines whose referral sessions count as AI traffic (the KPI spec).
# chat.openai.com is ChatGPT's former address, so old referrals still count.
AI_TRAFFIC_HOSTS = (
    "chatgpt.com",
    "chat.openai.com",
    "perplexity.ai",
    "gemini.google.com",
    "claude.ai",
    "copilot.microsoft.com",
)


def _is_ai_referrer(host: str) -> bool:
    return any(host == h or host.endswith(f".{h}") for h in AI_TRAFFIC_HOSTS)


def _source_host(source: str) -> str:
    return (source or "").split("/")[0].strip().lower().removeprefix("www.")


def ai_traffic(run: AnalysisRun) -> dict:
    """AI-referred sessions from the latest completed GA sync for the brand."""
    connect = {"state": "connect", "value": None, "period": None}
    if run.organization_id is None:
        return connect
    ga = Integration.objects.filter(
        organization_id=run.organization_id,
        provider=Integration.Provider.GOOGLE_ANALYTICS,
        is_active=True,
    ).first()
    if ga is None:
        return connect
    snap = (
        GADataSnapshot.objects.filter(integration=ga, sync_status=GA_SYNC_COMPLETE)
        .order_by("-date_end", "-created_at")
        .first()
    )
    if snap is None:
        return {"state": "empty", "value": None, "period": None}
    sessions = sum(
        int(s.get("sessions") or 0)
        for s in snap.traffic_sources
        if _is_ai_referrer(_source_host(s.get("source")))
    )
    return {
        "state": "ready",
        "value": sessions,
        "period": {"start": str(snap.date_start), "end": str(snap.date_end)},
    }


def answer_kpis(run: AnalysisRun | None) -> dict:
    """The answer KPIs for the brand's tracked prompts over the last 30 days, from the
    single source of truth (services/prompt_kpis.py)."""
    if run is None:
        return {"visibility": None, "sov": None, "citations": None, "sentiment": None}
    from .prompt_kpis import DEFAULT_DAYS, prompt_kpis, window_for_days

    k = prompt_kpis(run, window_for_days(DEFAULT_DAYS))
    return {
        "visibility": k["ai_visibility"]["value"],
        "sov": k["share_of_voice"]["value"],
        "citations": k["citation_share"]["value"],
        "sentiment": k["sentiment"]["value"],
    }
