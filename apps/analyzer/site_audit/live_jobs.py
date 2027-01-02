"""What each part of a running Site Audit is doing right now, for the analysing screen.

The audit's engines run at the same time and finish in any order, so one percentage can't
say what is happening. The worker saves the parts' states here after each poll and the
progress endpoint reads them. They live in the cache, not on the run: they are worthless
once the run ends, and losing them only makes the screen fall back to the percentage.
"""

from __future__ import annotations

import logging

from django.core.cache import cache

logger = logging.getLogger("apps")

TTL_SEC = 30 * 60
# Part shown to the user -> the engines that do that work.
PARTS = {
    "pages": ("codoseo",),
    "links": ("siteone", "librecrawl"),
    "speed": ("lighthouse",),
    "access": ("geo",),
    "answers": ("prompts",),
}
REPORT = "report"  # what the worker does itself, after every engine has finished

WAITING, RUNNING, DONE, FAILED = "waiting", "running", "done", "failed"


def _state(statuses: list[str]) -> str:
    if RUNNING in statuses:
        return RUNNING
    return FAILED if statuses and all(s == "error" for s in statuses) else DONE


def _part(key: str, engines: list[str], job: dict) -> dict:
    live = job.get("live") or {}
    state = _state([(job.get(n) or {}).get("status") or RUNNING for n in engines])
    fractions = [float((live.get(n) or {}).get("fraction") or 0) for n in engines]
    part = {
        "key": key,
        "state": state,
        "fraction": round(sum(fractions) / len(fractions), 2) if state == RUNNING else 1,
        "done": None,
        "total": None,
    }
    for name in engines:
        counts = live.get(name) or {}
        if counts.get("done") is not None:
            part.update(done=int(counts["done"]), total=counts.get("total"))
    return part


def from_snapshot(job: dict) -> list[dict]:
    """[{key, state, fraction, done, total}] in display order. Counts are None when unknown."""
    selected = job.get("engines") or []
    parts = []
    for key, engines in PARTS.items():
        used = [n for n in engines if n in selected]
        if used:
            parts.append(_part(key, used, job))
    finished = bool(job.get("finished"))
    report = {"key": REPORT, "state": RUNNING if finished else WAITING, "fraction": 0}
    return [*parts, {**report, "done": None, "total": None}]


def _key(run_id: int) -> str:
    return f"analysis-live-jobs:{run_id}"


def save(run_id: int, job: dict) -> None:
    """Never raises: a cache problem must not fail a run that is otherwise fine."""
    try:
        cache.set(_key(run_id), from_snapshot(job), TTL_SEC)
    except Exception:
        logger.warning("Run %s: live job states not saved", run_id, exc_info=True)


def read(run_id: int) -> list[dict]:
    try:
        return cache.get(_key(run_id)) or []
    except Exception:
        logger.warning("Run %s: live job states not read", run_id, exc_info=True)
        return []
