"""Competitors: who the brand is compared with and how visible each is in AI answers."""

from __future__ import annotations

from django.db.models import F

from apps.analyzer.services.own_brand import is_own_brand

from ..scope import BrandScope, Query

TEXT_CHARS = 200


def _leaderboard(scope: BrandScope) -> list[dict]:
    return [
        {"name": row["name"], "is_this_brand": row["is_you"], "ai_visibility_pct": row["visibility"]}
        for row in scope.kpis()["leaderboard"]
    ]


def summary(scope: BrandScope) -> dict:
    board = _leaderboard(scope)
    rank = next((i + 1 for i, row in enumerate(board) if row["is_this_brand"]), None)
    return {"brand_rank": rank, "players": len(board), "leaderboard": board[:5]}


def _profiles(scope: BrandScope, query: Query) -> list[dict]:
    run = scope.run
    rows = run.competitors.all().order_by(F("relevance_score").desc(nulls_last=True), "id")
    if query.focus:
        rows = rows.filter(name__icontains=query.focus)
    return [
        {
            "name": c.name,
            "site": c.url,
            "positioning": (c.positioning or "")[:TEXT_CHARS],
            "tier": c.tier,
            "target_market": c.target_market,
            "pricing_model": c.pricing_model,
        }
        for c in rows[: query.limit * 2]
        if not is_own_brand(c.name or "", c.url or "", run.brand_name or "", run.url or "")
    ][: query.limit]


def detail(scope: BrandScope, query: Query) -> dict:
    return {
        "period": scope.kpis()["period"],
        "leaderboard": _leaderboard(scope),
        "competitors": _profiles(scope, query),
    }


def item_focus(scope: BrandScope, item_id: int) -> str:
    """The focus for one competitor's page: its name, when the competitor is this brand's."""
    name = scope.run.competitors.filter(pk=item_id).values_list("name", flat=True).first()
    return name or ""
