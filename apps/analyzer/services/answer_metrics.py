"""Metrics over a run's AI answers, shared by the views and the Overview KPIs.

Moved out of views/citations.py so the competitor matrix, citations and
rankings endpoints and the Overview KPIs compute each number exactly once.
Behaviour is unchanged."""

from __future__ import annotations

from collections import defaultdict

from django.db.models import Avg, Case, Count, FloatField, Q, Value, When

from ..models import AnalysisRun, PromptCitation, PromptResult


def norm_domain(d: str) -> str:
    return (d or "").strip().lower().removeprefix("www.")


def sentiment_case():
    """Map PromptResult.sentiment (label) to numeric -1..1 for DB-side averaging."""
    return Case(
        When(sentiment=PromptResult.Sentiment.POSITIVE, then=Value(1.0)),
        When(sentiment=PromptResult.Sentiment.NEGATIVE, then=Value(-1.0)),
        default=Value(0.0),
        output_field=FloatField(),
    )


def _results(run: AnalysisRun):
    return PromptResult.objects.filter(prompt_track__analysis_run=run, prompt_track__deleted_at__isnull=True)


def _engine_stats(run: AnalysisRun) -> tuple[dict[str, int], dict[str, int], dict[int, str]]:
    """Per-engine response totals, brand hits, and result id to engine."""
    totals: dict[str, int] = defaultdict(int)
    brand_hits: dict[str, int] = defaultdict(int)
    engine_of: dict[int, str] = {}
    for r in _results(run).values("id", "engine", "brand_mentioned"):
        eng = (r["engine"] or "").strip().lower()
        if not eng:
            continue
        totals[eng] += 1
        engine_of[r["id"]] = eng
        if r["brand_mentioned"]:
            brand_hits[eng] += 1
    return totals, brand_hits, engine_of


def _citing_results(run: AnalysisRun, engine_of: dict[int, str]) -> dict[str, dict[str, set]]:
    """domain to engine to the set of result ids citing it."""
    by_domain: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    rows = (
        PromptCitation.objects.filter(
            prompt_result__prompt_track__analysis_run=run,
            prompt_result__prompt_track__deleted_at__isnull=True,
        )
        .exclude(domain="")
        .values("domain", "prompt_result_id")
    )
    for r in rows:
        eng = engine_of.get(r["prompt_result_id"])
        if eng:
            by_domain[norm_domain(r["domain"])][eng].add(r["prompt_result_id"])
    return by_domain


def visibility_matrix(run: AnalysisRun) -> dict:
    """Brand + competitors as rows, engines as columns. The brand cell is its per-engine
    mention rate; a competitor cell is the share of that engine's answers citing its
    domain - the same basis, so cells compare across rows."""
    from ..pipeline.utils import extract_domain

    totals, brand_hits, engine_of = _engine_stats(run)
    citing = _citing_results(run, engine_of)
    engines = sorted(totals)

    def pct(hits: int, eng: str) -> float:
        total = totals.get(eng) or 0
        return round(hits / total * 100, 1) if total else 0.0

    rows = [
        {
            "name": run.brand_name or run.url,
            "domain": norm_domain(extract_domain(run.url or "")),
            "is_brand": True,
            "cells": {eng: pct(brand_hits.get(eng, 0), eng) for eng in engines},
        }
    ]
    for c in run.competitors.all():
        cdom = norm_domain(extract_domain(c.url or ""))
        by_eng = citing.get(cdom, {})
        rows.append(
            {
                "name": c.name or cdom or "Competitor",
                "domain": cdom,
                "is_brand": False,
                "cells": {eng: pct(len(by_eng.get(eng, ())), eng) for eng in engines},
            }
        )
    return {"engines": engines, "rows": rows}


def citation_totals(run: AnalysisRun) -> dict[str, int]:
    """Citations in the run's answers: total, pointing at the brand, at competitors."""
    counts = (
        PromptCitation.objects.filter(
            prompt_result__prompt_track__analysis_run=run,
            prompt_result__prompt_track__deleted_at__isnull=True,
        )
        .exclude(domain="")
        .aggregate(
            total=Count("id"),
            brand=Count("id", filter=Q(is_brand=True)),
            rival=Count("id", filter=Q(is_competitor=True)),
        )
    )
    return {k: counts[k] or 0 for k in ("total", "brand", "rival")}


def brand_sentiment(run: AnalysisRun) -> int | None:
    """0-100 over answers that name the brand (50 = neutral); None when none do."""
    avg = _results(run).filter(brand_mentioned=True).aggregate(avg=Avg(sentiment_case()))["avg"]
    return round((avg + 1) / 2 * 100) if avg is not None else None
