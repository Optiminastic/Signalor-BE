"""Actions: the brand's task list from the analysis (the Actions page), in page order."""

from __future__ import annotations

from collections import Counter

from apps.analyzer.agent_plan import done_action_count, ranked_open_actions
from apps.analyzer.models import UserAction

from ..scope import BrandScope, Query

TEXT_CHARS = 240


def _row(action: UserAction) -> dict:
    rec = action.recommendation
    return {
        "action_id": action.id,
        "title": action.title,
        "status": action.status,
        "priority": rec.priority if rec else "medium",
        "pillar": rec.pillar if rec else "",
        "top_fix": bool(rec and rec.is_top_fix),
        "minutes": rec.estimated_minutes if rec else 0,
        "what_to_do": (action.description or "")[:TEXT_CHARS],
    }


def _open(scope: BrandScope, focus: str = "") -> list[UserAction]:
    actions = ranked_open_actions(scope.run)
    if not focus:
        return actions
    needle = focus.lower()
    return [a for a in actions if needle in a.title.lower() or needle == a.status]


def summary(scope: BrandScope) -> dict:
    actions = _open(scope)
    by_status = Counter(action.status for action in actions)
    return {
        "open": len(actions),
        "in_progress": by_status[UserAction.ActionStatus.IN_PROGRESS],
        "done": done_action_count(scope.run),
        "next": [action.title for action in actions[:3]],
    }


def detail(scope: BrandScope, query: Query) -> dict:
    actions = _open(scope, query.focus)
    return {
        "open_matching": len(actions),
        "done": done_action_count(scope.run),
        "order": "the Actions page order: top fix first, then by rank and priority",
        "open_tasks": [_row(action) for action in actions[: query.limit]],
    }
