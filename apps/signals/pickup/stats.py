"""Pickup maths. Pure: plain dates and lists in, numbers out.

Answer engines fetch pages to answer questions now (citations follow in days);
training crawlers feed future models. They are measured separately."""

from __future__ import annotations

import math
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

ANSWER_BOTS = frozenset(
    {"oai-searchbot", "chatgpt-user", "perplexitybot", "perplexity-user", "claude-user", "claude-searchbot"}
)
MIN_SAMPLES = 5
MAX_SAMPLE_DAYS = 120
DEFAULT_WINDOW = (14, 21)  # the Plan tab's original fixed pickup lag
DEFAULT_CITATION_LAG = 7  # labelled fallback when only the crawl part is measured
DAY = 86400.0


def group_of(bot: str) -> str:
    return "answer" if bot in ANSWER_BOTS else "training"


def days(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / DAY


def median(values: list[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def p75(values: list[float]) -> float | None:
    """Nearest-rank 75th percentile."""
    if not values:
        return None
    s = sorted(values)
    return s[max(0, math.ceil(0.75 * len(s)) - 1)]


def _usable(values: list[float]) -> list[float]:
    return [v for v in values if 0 <= v <= MAX_SAMPLE_DAYS]


def recrawl_gaps(hits: list[tuple[str, datetime]]) -> list[float]:
    """Days between consecutive hits on the same path (same-day repeats ignored)."""
    by_path: dict[str, list[datetime]] = defaultdict(list)
    for path, at in hits:
        by_path[path].append(at)
    gaps = []
    for times in by_path.values():
        times.sort()
        gaps.extend(g for a, b in zip(times, times[1:], strict=False) if (g := days(a, b)) >= 1)
    return _usable(gaps)


def first_crawl_delays(lives: list[tuple[str, datetime]], hits: list[tuple[str, datetime]]) -> list[float]:
    """For each (path, live_at): days to the first hit on that path at or after going live."""
    by_path: dict[str, list[datetime]] = defaultdict(list)
    for path, at in hits:
        by_path[path].append(at)
    for times in by_path.values():
        times.sort()
    delays = []
    for path, live in lives:
        times = by_path.get(path, [])
        i = bisect_left(times, live)
        if i < len(times):
            delays.append(days(live, times[i]))
    return _usable(delays)


def citation_lags(
    cited: list[tuple[str, datetime]], hits: list[tuple[str, datetime]]
) -> tuple[list[float], int]:
    """For each (path, first cited at): days since the latest hit on that path before it.
    Returns (lags, citations with no prior crawl), the latter excluded from the lags."""
    by_path: dict[str, list[datetime]] = defaultdict(list)
    for path, at in hits:
        by_path[path].append(at)
    for times in by_path.values():
        times.sort()
    lags, uncrawled = [], 0
    for path, at in cited:
        times = by_path.get(path, [])
        i = bisect_left(times, at)
        if i == 0:
            uncrawled += 1
            continue
        lags.append(days(times[i - 1], at))
    return _usable(lags), uncrawled


@dataclass
class Part:
    median: float | None
    p75: float | None
    samples: int
    source: str  # what the number was measured from, or "default"

    def as_dict(self) -> dict:
        r = lambda v: None if v is None else round(v, 1)  # noqa: E731
        return {"median": r(self.median), "p75": r(self.p75), "samples": self.samples, "source": self.source}


def crawl_wait(first_delays: list[float], gaps: list[float], gaps_source: str) -> Part:
    """Prefer measured live -> first crawl; else half the recrawl interval (on average a
    new page waits half an interval for the next visit)."""
    if len(first_delays) >= MIN_SAMPLES:
        return Part(median(first_delays), p75(first_delays), len(first_delays), "live_to_first_crawl")
    if len(gaps) >= MIN_SAMPLES:
        med, high = median(gaps), p75(gaps)
        return Part(
            med / 2 if med is not None else None,
            high / 2 if high is not None else None,
            len(gaps),
            gaps_source,
        )
    return Part(None, None, len(first_delays) + len(gaps), "default")


def citation_lag(lags: list[float]) -> Part:
    if len(lags) >= MIN_SAMPLES:
        return Part(median(lags), p75(lags), len(lags), "crawl_to_citation")
    return Part(float(DEFAULT_CITATION_LAG), float(DEFAULT_CITATION_LAG), len(lags), "default")


def forecast(crawl: Part, cite: Part) -> dict:
    """The pickup window in whole days, with how much of it is measured."""
    if crawl.source == "default":
        return {"min_days": DEFAULT_WINDOW[0], "max_days": DEFAULT_WINDOW[1], "confidence": "estimate"}
    low = (crawl.median or 0) + (cite.median or 0)
    high = (crawl.p75 or 0) + (cite.p75 or 0)
    confidence = "measured" if cite.source != "default" else "partial"
    low_days = max(1, round(low))
    return {"min_days": low_days, "max_days": max(low_days, round(high)), "confidence": confidence}
