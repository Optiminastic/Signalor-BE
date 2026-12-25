"""
The dashboard snapshot every chat turn and run starts with: one short line of
headline figures per area, so common questions need no tool call.

Built from each area's ``summary`` and kept for a few minutes per brand. An area
that fails or has no data yet says so on its line; it never breaks the snapshot.
"""

from __future__ import annotations

import json
import logging

from django.core.cache import cache
from django.utils import timezone

from ...models import GrowthProgram
from .areas import AREAS, Area
from .scope import BrandScope, scope_for

logger = logging.getLogger("apps")
CACHE_SECONDS = 300
MAX_AREA_CHARS = 700
NO_ANALYSIS = "no finished analysis yet"
UNAVAILABLE = "could not be read just now"
HEADER = (
    "Dashboard snapshot (read {now} UTC{analysis}). Each line is one dashboard area: "
    "key | where the owner finds it | headline figures."
)
NO_ANALYSIS_NOTE = "; the brand has no finished analysis yet"
ANALYSIS_NOTE = "; latest analysis {date}"


def _cache_key(program: GrowthProgram) -> str:
    return f"growth:dashboard-snapshot:{program.organization_id}"


def _area_summary(area: Area, scope: BrandScope) -> dict | str:
    if area.needs_analysis and scope.run is None:
        return NO_ANALYSIS
    try:
        return area.summary(scope)
    except Exception:  # noqa: BLE001 - one broken area must not take the snapshot down
        logger.exception("growth agent: dashboard area %s summary failed", area.key)
        return UNAVAILABLE


def summaries(scope: BrandScope) -> dict[str, dict | str]:
    return {area.key: _area_summary(area, scope) for area in AREAS}


def _line(area: Area, value: dict | str) -> str:
    figures = value if isinstance(value, str) else json.dumps(value, default=str, separators=(",", ":"))
    return f"- {area.key} | {area.where} | {figures[:MAX_AREA_CHARS]}"


def _render(scope: BrandScope, values: dict[str, dict | str] | None = None) -> str:
    analysis = (
        ANALYSIS_NOTE.format(date=scope.run.created_at.date().isoformat())
        if scope.run is not None
        else NO_ANALYSIS_NOTE
    )
    header = HEADER.format(now=timezone.now().strftime("%Y-%m-%d %H:%M"), analysis=analysis)
    values = summaries(scope) if values is None else values
    return "\n".join([header, *(_line(area, values[area.key]) for area in AREAS)])


def text(program: GrowthProgram, values: dict[str, dict | str] | None = None) -> str:
    """The snapshot as prompt text, at most ``CACHE_SECONDS`` old.

    ``values`` are area summaries the caller already has (from ``summaries``); they are
    used only when the text has to be built, so the areas are not read twice.
    """
    key = _cache_key(program)
    cached = cache.get(key)
    if isinstance(cached, str):
        return cached
    rendered = _render(scope_for(program), values)
    cache.set(key, rendered, CACHE_SECONDS)
    return rendered
