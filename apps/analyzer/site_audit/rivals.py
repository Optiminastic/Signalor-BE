"""Which brands the AI answers name are the brand's direct competitors.

The Site Audit's leaderboard lists every brand its answers name. For a brand like
Pinterest that includes Notion and TikTok: named alongside it, but not selling the
same thing. One cheap model call sorts the named brands into direct competitors and
the rest, and only direct competitors are saved as the run's competitors and shown
on its leaderboard. If the call fails, nothing is filtered (the previous behaviour).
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
        f"The brand is {brand}. It sells: {category or 'unknown'}. Market: {market or 'unknown'}.\n"
        "Below are brands that AI assistants named in answers about this market.\n"
        "Return only the DIRECT competitors: brands a buyer would choose INSTEAD of "
        f"{brand} for the same need (same kind of product or service, same buyers). "
        "Leave out tools, platforms, marketplaces, media and brands that are merely "
        "mentioned alongside it or serve a different need.\n"
        "Use the names exactly as written. If none are direct competitors, return an empty list.\n"
        f"{listed}\n"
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
        tier="cheap",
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
