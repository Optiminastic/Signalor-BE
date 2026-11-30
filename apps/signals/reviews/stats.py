"""Deterministic review stats over the fetched reviews. Pure, no AI."""

from __future__ import annotations

from datetime import datetime, timedelta

RECENT_DAYS = 90
NEEDS_REPLY_MAX_STARS = 2


def breakdown(reviews: list[dict]) -> dict[str, int]:
    counts = {str(s): 0 for s in range(1, 6)}
    for r in reviews:
        if r.get("rating"):
            counts[str(r["rating"])] += 1
    return counts


def reply_rate(reviews: list[dict]) -> float | None:
    """Share of fetched reviews with an owner reply, as a percentage."""
    if not reviews:
        return None
    return round(100 * sum(1 for r in reviews if r.get("replied")) / len(reviews), 1)


def recent_average(reviews: list[dict], now: datetime) -> float | None:
    cutoff = now - timedelta(days=RECENT_DAYS)
    stars = [
        r["rating"] for r in reviews if r.get("rating") and r.get("posted_at") and r["posted_at"] >= cutoff
    ]
    return round(sum(stars) / len(stars), 2) if stars else None


def needs_reply(rating: int | None, replied: bool) -> bool:
    return rating is not None and rating <= NEEDS_REPLY_MAX_STARS and not replied
