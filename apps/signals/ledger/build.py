"""Assemble the ledger from every adapter and decide each action's result.

Pure apart from calling the adapters: the clock and the adapter set are passed in,
so the rules are tested without a database.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from .types import STAGE_KEYS, LedgerAction, Result

if TYPE_CHECKING:
    from .citations import Citations

logger = logging.getLogger(__name__)

MAX_ACTIONS = 500
# The first outcome window: before it passes there is nothing to judge yet.
FIRST_WINDOW = timedelta(days=7)
DEFAULT_DAYS, MIN_DAYS, MAX_DAYS = 90, 1, 365


@dataclass(frozen=True)
class Ledger:
    actions: list[LedgerAction]
    # Source name -> whether it answered. A failed source is False, never missing.
    sources: dict[str, bool]


def clamp_days(raw: Any) -> int:
    """The window in days from an untrusted query value: 1-365, default 90."""
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_DAYS
    return max(MIN_DAYS, min(MAX_DAYS, days))


def build_ledger(org: Any, since: datetime, adapters: Mapping[str, Any]) -> Ledger:
    """Every adapter's actions, newest first, capped. One failing source is logged and
    reported as unavailable; it never takes the others down."""
    actions: list[LedgerAction] = []
    sources: dict[str, bool] = {}
    for name, adapter in adapters.items():
        try:
            actions.extend(adapter(org, since))
            sources[name] = True
        except Exception:  # noqa: BLE001 - a bad source must degrade, not fail, the ledger
            logger.exception("signals: ledger source %s failed for org %s", name, getattr(org, "pk", None))
            sources[name] = False
    actions.sort(key=lambda a: a.at, reverse=True)
    return Ledger(actions=actions[:MAX_ACTIONS], sources=sources)


_NOT_LIVE = {
    "open": "The pull request is open, waiting to be merged.",
}


def result_for(action: LedgerAction, now: datetime) -> tuple[Result, str]:
    """Until the outcome engine exists: waiting while too early, unknown after."""
    if action.live_at is None:
        return Result.WAITING, _NOT_LIVE.get(action.status, "Not live yet, so there is nothing to measure.")
    age = now - action.live_at
    if age < FIRST_WINDOW:
        days = max(0, age.days)
        return (
            Result.WAITING,
            f"Live {days} day{'s' if days != 1 else ''} ago; the first 7-day window has not passed yet.",
        )
    return (
        Result.UNKNOWN,
        "Live, but visits and orders are not measured yet. Connect the Signalor tracker to see what it caused.",
    )


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat().replace("+00:00", "Z") if dt else None


def safe_citations(finder: Any, org: Any, actions: list[LedgerAction], since: datetime) -> tuple[dict, bool]:
    """Citations per action, or nothing (and False) if the lookup fails: the ledger
    still answers without them."""
    try:
        return finder(org, actions, since), True
    except Exception:  # noqa: BLE001 - citations are an extra; they must not fail the ledger
        logger.exception("signals: citations failed for org %s", getattr(org, "pk", None))
        return {}, False


def _stages(action: LedgerAction, cited: Citations | None) -> list[dict[str, Any]]:
    stages = {key: {"key": key, "at": None, "detail": None} for key in STAGE_KEYS}
    stages["live"] = {"key": "live", "at": _iso(action.live_at), "detail": action.live_detail}
    if cited:
        stages["cited"] = {"key": "cited", "at": _iso(cited.first_at), "detail": cited.detail}
    return list(stages.values())


def _prompts(cited: Citations | None) -> list[dict[str, Any]]:
    if not cited:
        return []
    return [{"prompt": p, "engine": e, "at": _iso(at)} for p, e, at in cited.prompts]


def serialize(action: LedgerAction, now: datetime, cited: Citations | None = None) -> dict[str, Any]:
    """The API shape, matching the frontend's SignalAction (snake_case on the wire)."""
    result, why = result_for(action, now)
    return {
        "id": action.id,
        "source": action.source,
        "kind": str(action.kind),
        "title": action.title,
        "target_url": action.target_url,
        "placed_on": action.placed_on or None,
        "evidence_url": action.evidence_url or None,
        "actor": str(action.actor),
        "status": action.status,
        "at": _iso(action.at),
        "stages": _stages(action, cited),
        # AI answers that cited the action's own page: prompt, engine, when.
        "citations": _prompts(cited),
        # Not measured until the tracker exists: null, never zero.
        "traffic": {"clicks": None, "visits": None, "carts": None, "orders": None, "revenue": None},
        "result": str(result),
        "why": why,
        "windows": [],
    }
