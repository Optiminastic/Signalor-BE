"""Gather a brand's crawler hits, go-live dates and citations, and compute its pickup forecast."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from urllib.parse import urlparse

from django.core.cache import cache
from django.utils import timezone

from apps.analyzer.models import CrawlerHit, PromptCitation

from . import stats

logger = logging.getLogger(__name__)

WINDOW_DAYS = 90
MAX_HITS = 50_000
MAX_PATHS = 20
CACHE_SECONDS = 3600
RECENT_DAYS = 30

Hits = list[tuple[str, datetime]]


def norm_path(value: str) -> str:
    path = urlparse(value or "").path if "://" in (value or "") else (value or "").split("?", 1)[0]
    return path.rstrip("/") or "/"


def _hits(org, since: datetime) -> tuple[Hits, Hits, list[tuple[str, str, datetime]]]:
    rows = list(
        CrawlerHit.objects.filter(organization=org, hit_at__gte=since)
        .order_by("-hit_at")
        .values_list("bot", "path", "hit_at")[:MAX_HITS]
    )
    answer = [(norm_path(p), at) for bot, p, at in rows if stats.group_of(bot) == "answer"]
    training = [(norm_path(p), at) for bot, p, at in rows if stats.group_of(bot) == "training"]
    return answer, training, rows


def _lives(org, since: datetime) -> list[tuple[str, datetime]]:
    """(path, live_at) for actions that went live, from the signals ledger."""
    from apps.signals.ledger.adapters import ADAPTERS
    from apps.signals.ledger.build import build_ledger

    try:
        actions = build_ledger(org, since, ADAPTERS).actions
    except Exception:  # noqa: BLE001 - a ledger problem degrades the forecast, never fails it
        logger.exception("pickup: ledger failed for org %s", getattr(org, "pk", None))
        return []
    return [(norm_path(a.target_url), a.live_at) for a in actions if a.live_at and a.live_at >= since]


def _first_citations(org, since: datetime) -> list[tuple[str, datetime]]:
    rows = PromptCitation.objects.filter(
        is_brand=True,
        prompt_result__prompt_track__analysis_run__organization=org,
        prompt_result__prompt_track__deleted_at__isnull=True,
        prompt_result__checked_at__gte=since,
    ).values_list("url", "prompt_result__checked_at")
    first: dict[str, datetime] = {}
    for url, at in rows:
        path = norm_path(url)
        if path not in first or at < first[path]:
            first[path] = at
    return list(first.items())


def _bot_groups(rows: list[tuple[str, str, datetime]], answer: Hits, training: Hits, now: datetime) -> dict:
    recent = now - timedelta(days=RECENT_DAYS)
    out = {}
    for group, hits in (("answer", answer), ("training", training)):
        gaps = stats.recrawl_gaps(hits)
        times = [at for _p, at in hits]
        out[group] = {
            "recrawl_days": None if not gaps else round(stats.median(gaps) or 0, 1),
            "last_hit": max(times) if times else None,
            "hits_30d": sum(1 for at in times if at >= recent),
            "bots": sorted({bot for bot, _p, _at in rows if stats.group_of(bot) == group}),
        }
    return out


def _crawl_part(lives, answer: Hits, training: Hits) -> stats.Part:
    """Answer engines first (they drive citations); training crawlers only as a fallback."""
    part = stats.crawl_wait(
        stats.first_crawl_delays(lives, answer), stats.recrawl_gaps(answer), "answer_recrawl"
    )
    if part.source != "default":
        return part
    return stats.crawl_wait(
        stats.first_crawl_delays(lives, training), stats.recrawl_gaps(training), "training_recrawl"
    )


def _paths(paths: list[str], answer: Hits, training: Hits) -> list[dict]:
    out = []
    for raw in paths[:MAX_PATHS]:
        path = norm_path(raw)
        last = {
            g: max((at for p, at in hits if p == path), default=None)
            for g, hits in (("answer", answer), ("training", training))
        }
        out.append(
            {"path": path, "last_answer_crawl": last["answer"], "last_training_crawl": last["training"]}
        )
    return out


def compute(org, paths: list[str], now: datetime | None = None) -> dict:
    now = now or timezone.now()
    since = now - timedelta(days=WINDOW_DAYS)
    answer, training, rows = _hits(org, since)
    lags, uncrawled = stats.citation_lags(_first_citations(org, since), answer or training)
    crawl = _crawl_part(_lives(org, since), answer, training)
    cite = stats.citation_lag(lags)
    return {
        "telemetry": bool(rows),
        "window_days": WINDOW_DAYS,
        "forecast": stats.forecast(crawl, cite),
        "parts": {"crawl_wait": crawl.as_dict(), "citation_lag": cite.as_dict()},
        "citations_without_crawl": uncrawled,
        "bots": _bot_groups(rows, answer, training, now),
        "paths": _paths(paths, answer, training),
    }


def pickup_for(org, paths: list[str]) -> dict:
    """Cached for an hour per brand and set of paths: indexed queries, but not free."""
    key = f"signals:pickup:{org.pk}:{','.join(sorted(norm_path(p) for p in paths[:MAX_PATHS]))}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    result = compute(org, paths)
    cache.set(key, result, CACHE_SECONDS)
    return result
