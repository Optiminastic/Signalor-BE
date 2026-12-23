"""Recommendations: what the latest analysis found wrong, most important first."""

from __future__ import annotations

from collections import Counter

from django.db.models import Q

from apps.analyzer.models import Recommendation

from ..scope import BrandScope, Query

PRIORITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
UNRANKED = 10_000
TEXT_CHARS = 300
PAGES_SHOWN = 3


def _sort_key(rec: Recommendation) -> tuple:
    rank = rec.daily_priority_rank if rec.daily_priority_rank > 0 else UNRANKED
    return (0 if rec.is_top_fix else 1, rank, PRIORITY_ORDER.get(rec.priority, 4), rec.id)


def _ranked(scope: BrandScope, focus: str = "") -> list[Recommendation]:
    recs = scope.run.recommendations.all()
    if focus:
        recs = recs.filter(Q(title__icontains=focus) | Q(pillar__icontains=focus) | Q(priority__iexact=focus))
    return sorted(recs, key=_sort_key)


def _pages(rec: Recommendation) -> list[str]:
    pages = rec.affected_pages if isinstance(rec.affected_pages, list) else []
    urls = [page.get("url") if isinstance(page, dict) else page for page in pages]
    return [url for url in urls if isinstance(url, str)][:PAGES_SHOWN]


def _row(rec: Recommendation) -> dict:
    return {
        "recommendation_id": rec.id,
        "title": rec.title,
        "pillar": rec.pillar,
        "priority": rec.priority,
        "top_fix": rec.is_top_fix,
        "why": (rec.why or rec.description or "")[:TEXT_CHARS],
        "what_to_do": (rec.action or "")[:TEXT_CHARS],
        "expected_impact": rec.impact_estimate,
        "difficulty": rec.difficulty,
        "minutes": rec.estimated_minutes,
        "pages": _pages(rec),
    }


def summary(scope: BrandScope) -> dict:
    recs = _ranked(scope)
    by_priority = Counter(rec.priority for rec in recs)
    return {
        "total": len(recs),
        "by_priority": {key: by_priority[key] for key in PRIORITY_ORDER if by_priority[key]},
        "top": [rec.title for rec in recs[:3]],
    }


def detail(scope: BrandScope, query: Query) -> dict:
    recs = _ranked(scope, query.focus)
    return {
        "matching": len(recs),
        "order": "top fix first, then by daily rank and priority",
        "recommendations": [_row(rec) for rec in recs[: query.limit]],
    }
