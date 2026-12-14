"""Which brands the AI answers name are the brand's direct competitors.

The Site Audit's leaderboard lists every brand its answers name. For Pinterest that
includes Instagram, Notion and TikTok: named alongside it, but bought for a different
need. One model call keeps only the direct competitors (same core job, so a buyer picks
one or the other). The brand's own add/remove choices (CompetitorChoice) are applied on
top by the caller. If the call fails, nothing is filtered (every named brand is kept).
"""

from __future__ import annotations

import logging

from pydantic import BaseModel, Field

from core.llm.structured import ask_structured

from ..services.own_brand import brand_key

logger = logging.getLogger("apps")

MAX_CANDIDATES = 30


class DirectCompetitors(BaseModel):
    direct: list[str] = Field(default_factory=list)


def _brief(brand: str, category: str, market: str, names: list[str]) -> str:
    listed = "\n".join(f"- {n}" for n in names)
    return (
        f"Brand: {brand}. What it is: {category or 'work it out from the name'}. Market: {market or 'global'}.\n\n"
        "A DIRECT competitor is a product whose core job is the same as this brand's core job, "
        "so a buyer picks one or the other. A broad platform that merely has an overlapping feature "
        "is NOT a direct competitor (e.g. a general social network is not a direct competitor of a "
        "niche tool just because people share images on both). Tools, marketplaces, media and "
        "brands named only alongside it are not direct competitors.\n\n"
        "From the list below, return the names (exactly as written) that are direct competitors. "
        "None is fine.\n"
        f"{listed}\n\n"
        'Return JSON only: {"direct": [str]}'
    )


def audit_context(job: dict) -> tuple[str, str, str]:
    """The brand, what it sells and its market, as the Site Audit worked them out."""
    result = (job.get("prompts") or {}).get("result") or {}
    ov = job.get("overview") or {}
    brand = str(result.get("brand") or ov.get("brand") or "")
    return brand, str(result.get("category") or ""), str(result.get("market") or "")


def direct_competitors(job: dict, names: list[str]) -> set[str] | None:
    """``brand_key``s of the names that are direct competitors; None when unknown
    (no brand, no names, or the model call failed): the caller keeps everyone."""
    brand, category, market = audit_context(job)
    names = [n for n in names if n][:MAX_CANDIDATES]
    if not brand or not names:
        return None
    result = ask_structured(
        _brief(brand, category, market, names),
        DirectCompetitors,
        tier="medium",
        max_tokens=600,
        purpose="Leaderboard direct competitors",
    )
    if result is None:
        logger.warning("direct competitor check failed for %s; keeping every named brand", brand)
        return None
    allowed = {brand_key(n) for n in names}
    return {brand_key(n) for n in result.direct if brand_key(n) in allowed}


def keep_direct(rows: list[dict], direct: set[str] | None, *, name_key: str = "name") -> list[dict]:
    """``rows`` without the brands that are not direct competitors. The brand itself
    (``is_you``) always stays; ``direct=None`` keeps everyone."""
    if direct is None:
        return rows
    return [r for r in rows if r.get("is_you") or brand_key(str(r.get(name_key) or "")) in direct]
