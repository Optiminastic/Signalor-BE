"""AI crawler activity for one brand: who visited, how often, and which pages.

Read from ``CrawlerHit`` rows. Shared by the Crawlers page and the Growth Agent,
so both report the same counts. Carries no credentials.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.db.models import Count
from django.db.models.functions import TruncDate
from django.utils import timezone

from ..crawler_bots import BOT_LABELS
from ..models import CrawlerHit

DEFAULT_DAYS = 30
TOP_PAGES = 10


def activity(org, days: int = DEFAULT_DAYS) -> dict:
    """Total hits, per-day and per-bot counts and the most crawled pages over ``days``."""
    since = timezone.now() - timedelta(days=days)
    hits = CrawlerHit.objects.filter(organization=org, hit_at__gte=since)

    by_day: dict[str, dict[str, int]] = defaultdict(dict)
    for row in hits.annotate(day=TruncDate("hit_at")).values("day", "bot").annotate(n=Count("id")):
        by_day[row["day"].isoformat()][row["bot"]] = row["n"]

    return {
        "total_hits": hits.count(),
        "days": [{"date": day, "bots": bots} for day, bots in sorted(by_day.items())],
        "bots": [
            {"bot": row["bot"], "label": BOT_LABELS.get(row["bot"], row["bot"]), "hits": row["n"]}
            for row in hits.values("bot").annotate(n=Count("id")).order_by("-n")
        ],
        "pages": _top_pages(hits),
    }


def _top_pages(hits) -> list[dict]:
    """The most crawled pages, each with how often every bot read it."""
    top = list(hits.values("path").annotate(n=Count("id")).order_by("-n", "path")[:TOP_PAGES])
    by_path: dict[str, dict[str, int]] = defaultdict(dict)
    on_top = hits.filter(path__in=[row["path"] for row in top])
    for row in on_top.values("path", "bot").annotate(n=Count("id")):
        by_path[row["path"]][row["bot"]] = row["n"]
    return [{"path": row["path"], "hits": row["n"], "bots": by_path[row["path"]]} for row in top]
