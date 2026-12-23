"""
``read_dashboard``: the agent's one way into the rest of the Signalor dashboard.

The model picks an area from a fixed list; the brand always comes from the
program, so a call can never reach another customer's data.
"""

from __future__ import annotations

import logging

from ...models import GrowthProgram
from ..context import areas, cards
from ..context.scope import MAX_LIMIT, Query, scope_for
from .results import Failure, ToolResult, nearest

logger = logging.getLogger("apps")
NO_ANALYSIS_MESSAGE = "This brand has no finished analysis yet, so this area has no data."
NO_ANALYSIS_HINT = "Tell the owner the first analysis is still running or has not been started."


def _area_lines() -> str:
    lines = []
    for area in areas.AREAS:
        focus = f" focus: {area.focus_hint}." if area.focus_hint else ""
        lines.append(f"- {area.key} ({area.title}): {area.covers}.{focus}")
    return "\n".join(lines)


READ_DASHBOARD_DESCRIPTION = (
    "Read one area of the brand's Signalor dashboard, exactly as its page shows it. Use it for any "
    "figure or list the dashboard snapshot does not already give. Areas:\n" + _area_lines()
)
READ_DASHBOARD_PARAMETERS = {
    "type": "object",
    "properties": {
        "area": {"type": "string", "enum": areas.keys()},
        "focus": {"type": "string", "description": "Optional: narrows the list (see the area)."},
        "limit": {"type": "integer", "description": f"Rows to return, 1 to {MAX_LIMIT}. Default 10."},
    },
    "required": ["area"],
}


def read_dashboard(program: GrowthProgram, args: dict) -> ToolResult:
    key = str(args.get("area") or "").strip().lower()
    area = areas.get(key)
    if area is None:
        options = nearest(key, areas.keys()) or areas.keys()
        return ToolResult.fail(
            Failure.INVALID, f"Unknown area {key!r}.", f"Use one of: {', '.join(options)}."
        )
    scope = scope_for(program)
    if area.needs_analysis and scope.run is None:
        return ToolResult.fail(Failure.UNAVAILABLE, NO_ANALYSIS_MESSAGE, NO_ANALYSIS_HINT)
    data = area.detail(scope, Query.from_args(args))
    return ToolResult.success(
        {"area": area.key, "where": area.where, **data}, card=_card(area.key, area.title, data)
    )


def _card(key: str, title: str, data: dict) -> dict | None:
    try:
        return cards.build(key, title, data)
    except Exception:  # noqa: BLE001 - a card is decoration; the read itself must still succeed
        logger.exception("growth agent: could not build the %s card", key)
        return None
