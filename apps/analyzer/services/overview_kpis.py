"""The Overview's five numbers, computed on the server in one request.

Same definitions the dashboard used to compute in the browser from four APIs:
- AI visibility: the brand's mention rate per engine, averaged across engines.
- Share of voice: the brand's visibility over the sum of the brand's and its
  competitors' visibility (null when nobody is mentioned).
- Citation share: brand citations over all citations, as a whole percent.
- Sentiment: 0-100 over answers that name the brand (50 neutral).
- AI traffic: Google Analytics sessions referred by AI engines, from the
  latest GA sync ("connect" when the brand has no Google Analytics).
Each comes with the same number from the brand's previous completed analysis."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from apps.integrations.models import GADataSnapshot, Integration
from apps.signals.collect.sources import ai_engine

from ..models import AnalysisRun
from .answer_metrics import brand_sentiment, citation_totals, visibility_matrix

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


def citation_share(run: AnalysisRun) -> int | None:
    totals = citation_totals(run)
    return round(totals["brand"] / totals["total"] * 100) if totals["total"] else None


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
        int(s.get("sessions") or 0) for s in snap.traffic_sources if ai_engine(_source_host(s.get("source")))
    )
    return {
        "state": "ready",
        "value": sessions,
        "period": {"start": str(snap.date_start), "end": str(snap.date_end)},
    }


def answer_kpis(run: AnalysisRun | None) -> dict:
    """Visibility, share of voice, citation share and sentiment for one analysis."""
    if run is None:
        return {"visibility": None, "sov": None, "citations": None, "sentiment": None}
    visibility, sov = visibility_and_sov(run)
    return {
        "visibility": visibility,
        "sov": sov,
        "citations": citation_share(run),
        "sentiment": brand_sentiment(run),
    }


def _kpi(value, previous) -> dict:
    change = _round(value - previous) if value is not None and previous is not None else None
    return {"value": value, "previous": previous if value is not None else None, "change": change}


def overview_kpis(run: AnalysisRun) -> dict:
    prior = previous_run(run)
    now, before = answer_kpis(run), answer_kpis(prior)
    return {
        "run": {"slug": run.slug, "created_at": run.created_at.isoformat()},
        "previous_run": {"slug": prior.slug, "created_at": prior.created_at.isoformat()} if prior else None,
        "ai_visibility": {**_kpi(now["visibility"], before["visibility"]), "unit": "%"},
        "share_of_voice": {**_kpi(now["sov"], before["sov"]), "unit": "%"},
        "citation_share": {**_kpi(now["citations"], before["citations"]), "unit": "%"},
        "sentiment": {**_kpi(now["sentiment"], before["sentiment"]), "unit": "0-100"},
        "ai_traffic": ai_traffic(run),
    }
