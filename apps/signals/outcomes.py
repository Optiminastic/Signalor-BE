"""The outcome engine (Signals epic, Feature 8): a deterministic result for each live
fix or content action, from its before-vs-after daily averages. No model decides a
result; the thresholds below are the whole rule, so anyone can check a label.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .ledger.types import BACKLINK_KINDS, LedgerAction, Result
from .windows import site_path

# AI engines usually take 2-3 weeks to pick up a change (the Plan tab's impact window).
MIN_AGE = timedelta(days=14)
JUDGE_WINDOWS = ("30", "14")  # the longest that has passed
MIN_LIFT_RATIO = 1.25
MIN_ABS_LIFT = 0.2  # per day
OVERLAP_BEFORE = timedelta(days=7)


@dataclass(frozen=True)
class Verdict:
    result: Result
    why: str
    window: int | None = None
    signal: str = ""
    before: float | None = None
    after: float | None = None


@dataclass(frozen=True)
class Lift:
    signal: str
    before: float
    after: float

    @property
    def moved(self) -> bool:
        return self.after >= self.before * MIN_LIFT_RATIO and self.after - self.before >= MIN_ABS_LIFT

    @property
    def ratio(self) -> float:
        return self.after / self.before if self.before else float("inf")


def _judged_window(rows: list[dict]) -> str | None:
    """The longest judging window that has passed for any measured signal."""
    for w in JUDGE_WINDOWS:
        if any(r["after"].get(w) is not None for r in rows):
            return w
    return None


def _lifts(rows: list[dict], window: str) -> list[Lift]:
    return [
        Lift(r["signal"].removesuffix(" / day"), r["baseline"], r["after"][window])
        for r in rows
        if r["baseline"] is not None and r["after"].get(window) is not None
    ]


def _sentence(lift: Lift) -> str:
    return f"{lift.signal} rose from {lift.before:g} to {lift.after:g} a day"


def classify(action: LedgerAction, rows: list[dict], others: list[LedgerAction], now: datetime) -> Verdict:
    """The result for one live fix or content action, given its window rows and the
    brand's other actions (overlaps are checked against the window actually judged)."""
    if action.live_at is None or now - action.live_at < MIN_AGE:
        return Verdict(
            Result.WAITING, "Live under 14 days; AI engines usually take 2-3 weeks to pick up a change."
        )
    window = _judged_window(rows)
    lifts = _lifts(rows, window) if window else []
    if not lifts:
        return Verdict(Result.UNKNOWN, "None of this action's signals is measured yet.")
    best = max(lifts, key=lambda lift: (lift.moved, lift.ratio))
    base = {"window": int(window), "signal": best.signal, "before": best.before, "after": best.after}
    if not best.moved:
        return Verdict(Result.FLAT, f"No signal moved in the first {window} days after it went live.", **base)
    overlapping = overlaps(action, others, int(window))
    if overlapping:
        names = ", ".join(f'"{a.title}"' for a in overlapping[:2])
        return Verdict(
            Result.MIXED,
            f"{_sentence(best)}, but {names} went live around the same time, so credit is shared.",
            **base,
        )
    return Verdict(
        Result.LIKELY, f"{_sentence(best)} after it went live, and nothing else changed there.", **base
    )


def _scope(action: LedgerAction) -> str | None:
    return site_path(action)


def overlaps(action: LedgerAction, others: list[LedgerAction], window_days: int) -> list[LedgerAction]:
    """Other live fix/content actions on the same page (or site-wide on either side)
    that went live from a week before this one until the end of its window."""
    if action.live_at is None:
        return []
    start, end = action.live_at - OVERLAP_BEFORE, action.live_at + timedelta(days=window_days)
    scope = _scope(action)
    return [
        o
        for o in others
        if o.id != action.id
        and o.kind not in BACKLINK_KINDS
        and o.live_at is not None
        and start <= o.live_at <= end
        and (scope is None or _scope(o) is None or _scope(o) == scope)
    ]


def judged(action: LedgerAction) -> bool:
    """The engine judges live fixes and content; backlinks get Direct from visits."""
    return action.kind not in BACKLINK_KINDS and action.live_at is not None
