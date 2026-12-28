"""The ten pillars, their points and how checks add up. Pure: no network, no database.

A pillar's score (0-100) is the weighted average of its checks. A check or pillar that
could not be measured is left out and its weight shared among the rest, never counted
as 0 (the same rule as services/score_engine.py)."""

from __future__ import annotations

from dataclasses import dataclass, field

VERSION = 2

# key -> (label, points). The points are the user's own weighting and add up to 100.
PILLARS: dict[str, tuple[str, int]] = {
    "brand_entity": ("Brand entity strength", 15),
    "content_authority": ("Content authority & relevance", 15),
    "third_party": ("Third-party authority", 15),
    "crawlability": ("Retrieval & crawlability", 10),
    "semantic": ("Semantic & contextual relevance", 10),
    "structured_data": ("Structured data", 10),
    "eeat": ("E-E-A-T & trust", 10),
    "freshness": ("Content freshness", 5),
    "multiplatform": ("Multiplatform presence", 5),
    "llm_mentions": ("LLM citations & mentions", 5),
}


@dataclass(frozen=True)
class Check:
    """One thing looked at. ``value`` is 0 to 1, or None when it could not be measured."""

    label: str
    weight: int
    value: float | None
    detail: str = ""


@dataclass(frozen=True)
class Measure:
    checks: list[Check] = field(default_factory=list)
    reason: str = ""  # why the pillar has no score, in the owner's words


def yes(label: str, weight: int, ok: bool, detail: str = "") -> Check:
    return Check(label, weight, 1.0 if ok else 0.0, detail)


def pillar_score(checks: list[Check]) -> float | None:
    known = [c for c in checks if c.value is not None]
    total = sum(c.weight for c in known)
    if not total:
        return None
    return round(100 * sum(c.weight * min(1.0, max(0.0, c.value)) for c in known) / total, 1)


def _pillar(key: str, measure: Measure) -> dict:
    label, points = PILLARS[key]
    score = pillar_score(measure.checks)
    return {
        "key": key,
        "label": label,
        "max": points,
        "score": score,
        "points": None if score is None else round(score * points / 100, 1),
        "reason": (measure.reason or "Not enough data yet.") if score is None else "",
        "checks": [
            {
                "label": c.label,
                "value": None if c.value is None else round(100 * min(1.0, max(0.0, c.value))),
                "detail": c.detail,
            }
            for c in measure.checks
        ],
    }


def compute(measures: dict[str, Measure]) -> dict:
    """Every pillar in order, and the total out of 100 over the ones that were measured."""
    pillars = [_pillar(key, measures.get(key) or Measure()) for key in PILLARS]
    scored = [p for p in pillars if p["score"] is not None]
    weight = sum(p["max"] for p in scored)
    value = round(sum(p["score"] * p["max"] for p in scored) / weight, 1) if weight else None
    return {"value": value, "version": VERSION, "measured_points": weight, "pillars": pillars}
