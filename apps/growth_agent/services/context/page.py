"""
Page awareness: which dashboard page the owner opened the chat from.

The page name arrives from the browser, so it is only ever used to pick an entry
from the fixed area table, and an item id is only used after the area confirms it
belongs to this brand. Anything else is ignored.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...models import GrowthProgram
from . import areas
from .scope import scope_for

NOTE = (
    "\n\nThe owner opened this chat from the dashboard's {title} page ({where}). When their message says "
    '"this", "here" or "this page", or names no subject, they mean that page: call read_dashboard with '
    'area "{key}"{focus} before answering.'
)
FOCUS = ' and focus "{focus}" (the item they had open)'


@dataclass(frozen=True)
class PageContext:
    """A validated origin page: an area key and, optionally, the item open on it."""

    area: str = ""
    item: int | None = None

    @classmethod
    def from_request(cls, page: str, item: int | None = None) -> PageContext:
        area = areas.for_page(page or "")
        if area is None:
            return cls()
        return cls(area=area.key, item=item if area.item_focus and item and item > 0 else None)


def note(program: GrowthProgram, context: PageContext) -> str:
    """The line added to the system prompt for this turn; "" when there is no known page."""
    area = areas.get(context.area)
    if area is None:
        return ""
    focus = ""
    if context.item and area.item_focus:
        scope = scope_for(program)
        focus = area.item_focus(scope, context.item) if scope.run is not None else ""
    quoted = FOCUS.format(focus=focus.replace('"', "'")) if focus else ""
    return NOTE.format(title=area.title, where=area.where, key=area.key, focus=quoted)
