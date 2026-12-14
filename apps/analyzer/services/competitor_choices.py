"""A brand owner's own competitor list, applied to every analysis.

Owners add competitors the AI answers never named and remove ones they don't compete
with. Those decisions (CompetitorChoice) outlive any single analysis: each new
analysis drops removed competitors and re-adds added ones, so a re-analysis never
undoes the owner's edits. Visibility for an added competitor is measured in the real
answers (prompt_kpis), so one the engines never name honestly shows 0%.
"""

from __future__ import annotations

from ..models import CompetitorChoice
from .own_brand import brand_key


def record(organization, name: str, url: str, choice: str) -> None:
    """Save the owner's latest decision about one competitor (latest wins)."""
    key = brand_key(name)
    if organization is None or not key:
        return
    CompetitorChoice.objects.update_or_create(
        organization=organization,
        key=key,
        defaults={"name": name[:255], "url": url or "", "choice": choice},
    )


def _choices(organization) -> dict[str, CompetitorChoice]:
    if organization is None:
        return {}
    return {c.key: c for c in CompetitorChoice.objects.filter(organization=organization)}


def removed_keys(organization) -> set[str]:
    return {k for k, c in _choices(organization).items() if c.choice == CompetitorChoice.Choice.REMOVED}


def apply(organization, rows: list[dict]) -> list[dict]:
    """``rows`` ({name, url, visibility}) without removed competitors, plus every added
    one not already there (visibility unknown until measured)."""
    choices = _choices(organization)
    kept = [
        r
        for r in rows
        if choices.get(brand_key(r["name"])) is None
        or choices[brand_key(r["name"])].choice != CompetitorChoice.Choice.REMOVED
    ]
    present = {brand_key(r["name"]) for r in kept}
    added = [
        {"name": c.name, "url": c.url, "visibility": None}
        for k, c in choices.items()
        if c.choice == CompetitorChoice.Choice.ADDED and k not in present
    ]
    return kept + added


def without_removed(organization, leaderboard: list[dict]) -> list[dict]:
    """A stored leaderboard without the brands the owner removed (the brand itself stays)."""
    removed = removed_keys(organization)
    if not removed:
        return leaderboard
    return [r for r in leaderboard if r.get("is_you") or brand_key(str(r.get("name") or "")) not in removed]
