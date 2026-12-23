"""AI visibility: the Overview KPIs and the Signalor score."""

from __future__ import annotations

from apps.analyzer.services.run_scoring import score_payload

from ..scope import BrandScope, Query

KPI_KEYS = ("ai_visibility", "share_of_voice", "citation_share", "sentiment")


def _kpi(kpi: dict) -> dict:
    return {
        "value": kpi.get("value"),
        "change_vs_previous_period": kpi.get("change"),
        "unit": kpi.get("unit"),
    }


def summary(scope: BrandScope) -> dict:
    kpis = scope.kpis()
    return {
        "period": kpis["period"],
        "ai_answers_checked": kpis["answers"]["current"],
        **{key: kpis[key]["value"] for key in KPI_KEYS},
        "ai_visibility_change": kpis["ai_visibility"]["change"],
        "signalor_score": score_payload(scope.run).get("value"),
    }


def detail(scope: BrandScope, _query: Query) -> dict:
    kpis = scope.kpis()
    score = score_payload(scope.run)
    return {
        "period": kpis["period"],
        "previous_period": kpis["previous_period"],
        "tracked_prompts": kpis["prompts"],
        "ai_answers": kpis["answers"],
        **{key: _kpi(kpis[key]) for key in KPI_KEYS},
        "ai_referred_sessions": kpis["ai_traffic"],
        "signalor_score": {
            "value": score.get("value"),
            "inputs_counted": score.get("used"),
            "inputs_left_out": score.get("left_out"),
        },
        "meaning": {
            "ai_visibility": "share of AI answers that name the brand",
            "share_of_voice": "the brand's mentions among its own and its competitors' mentions",
            "citation_share": "cited sources that are pages on the brand's site",
            "sentiment": "tone of the answers that name the brand, 0 to 100",
        },
    }
