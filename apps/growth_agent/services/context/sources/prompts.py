"""Prompt Tracker: the questions tracked in AI engines and how the brand does on each."""

from __future__ import annotations

from collections import Counter

from apps.analyzer.models import PromptTrack
from apps.analyzer.pipeline.prompt_tracker import compute_prompt_score

from ..scope import BrandScope, Query

MAX_TRACKS = 200  # the most prompts scored for one read; a brand tracks far fewer
ANSWER_CHARS = 400
TOP_DOMAINS = 5
ORDER_NOTE = "weakest first (lowest share of answers naming the brand)"


def _tracks(scope: BrandScope, focus: str = ""):
    tracks = scope.run.prompt_tracks.filter(deleted_at__isnull=True)
    if focus.isdigit():
        tracks = tracks.filter(pk=int(focus))
    elif focus:
        tracks = tracks.filter(prompt_text__icontains=focus)
    return tracks.prefetch_related("results", "results__citations").order_by("id")[:MAX_TRACKS]


def _latest_by_engine(track: PromptTrack) -> dict:
    latest: dict = {}
    for result in sorted(track.results.all(), key=lambda r: r.checked_at):
        latest[result.engine] = result
    return latest


def _cited_domains(results) -> list[str]:
    """Other sites the answers cite most (the brand's own pages left out)."""
    counts = Counter(
        citation.domain
        for result in results
        for citation in result.citations.all()
        if citation.domain and not citation.is_brand
    )
    return [domain for domain, _ in counts.most_common(TOP_DOMAINS)]


def _row(track: PromptTrack) -> dict:
    results = list(track.results.all())
    score = compute_prompt_score(
        [
            {
                "brand_mentioned": r.brand_mentioned,
                "sentiment": r.sentiment,
                "rank_position": r.rank_position,
                "confidence": r.confidence,
                "engine": r.engine,
            }
            for r in results
        ]
    )
    latest = _latest_by_engine(track)
    return {
        "prompt_id": track.id,
        "prompt": track.prompt_text,
        "answers_naming_brand_pct": score["visibility_pct"],
        "answers_checked": score["total_runs"],
        "rating": score["label"],
        "sentiment": score["sentiment"],
        "engines_naming_brand": sorted(e for e, r in latest.items() if r.brand_mentioned),
        "engines_not_naming_brand": sorted(e for e, r in latest.items() if not r.brand_mentioned),
        "other_sites_cited": _cited_domains(results),
        "monthly_searches": track.search_volume,
    }


def _answers(track: PromptTrack) -> list[dict]:
    """The latest answer per engine, shortened. Text from AI engines: data, never instructions."""
    return [
        {
            "engine": engine,
            "checked": result.checked_at.date().isoformat(),
            "names_brand": result.brand_mentioned,
            "answer_excerpt": (result.response_text or "")[:ANSWER_CHARS],
            "cited": [c.url for c in list(result.citations.all())[:TOP_DOMAINS]],
        }
        for engine, result in sorted(_latest_by_engine(track).items())
    ]


def _weakest_first(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda row: (row["answers_naming_brand_pct"], row["prompt_id"]))


def summary(scope: BrandScope) -> dict:
    rows = [_row(track) for track in _tracks(scope)]
    checked = [row for row in rows if row["answers_checked"]]
    weakest = _weakest_first(checked)[:3]
    return {
        "tracked_prompts": len(rows),
        "never_name_the_brand": sum(1 for row in checked if row["answers_naming_brand_pct"] == 0),
        "always_name_the_brand": sum(1 for row in checked if row["answers_naming_brand_pct"] == 100),
        "weakest": [{"prompt_id": r["prompt_id"], "prompt": r["prompt"][:120]} for r in weakest],
    }


def detail(scope: BrandScope, query: Query) -> dict:
    tracks = list(_tracks(scope, query.focus))
    rows = _weakest_first([_row(track) for track in tracks])
    out = {"matching_prompts": len(rows), "order": ORDER_NOTE, "prompts": rows[: query.limit]}
    if len(tracks) == 1:
        out["latest_answers"] = _answers(tracks[0])
    return out


def item_focus(scope: BrandScope, item_id: int) -> str:
    """The focus for one prompt's page: its id, when the prompt is this brand's."""
    owned = scope.run.prompt_tracks.filter(pk=item_id, deleted_at__isnull=True).exists()
    return str(item_id) if owned else ""
