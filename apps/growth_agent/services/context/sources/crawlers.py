"""AI crawlers: which AI bots visited the site in the last 30 days, and which pages."""

from __future__ import annotations

from apps.analyzer.services import crawler_logs

from ..scope import BrandScope, Query

NO_HITS_NOTE = (
    "No AI crawler visits recorded. Either none came, or the site's crawler tracking is not set up "
    "yet (Signals > Crawlers shows how)."
)


def _bots(activity: dict) -> list[dict]:
    return [{"bot": row["label"], "visits": row["hits"]} for row in activity["bots"]]


def summary(scope: BrandScope) -> dict:
    activity = crawler_logs.activity(scope.organization)
    return {"visits_last_30_days": activity["total_hits"], "top_bots": _bots(activity)[:3]}


def detail(scope: BrandScope, query: Query) -> dict:
    activity = crawler_logs.activity(scope.organization)
    out = {
        "days": crawler_logs.DEFAULT_DAYS,
        "visits": activity["total_hits"],
        "by_bot": _bots(activity),
        "most_crawled_pages": [
            {"path": page["path"], "hits": page["hits"]} for page in activity["pages"][: query.limit]
        ],
        "active_days": len(activity["days"]),
    }
    if not activity["total_hits"]:
        out["note"] = NO_HITS_NOTE
    return out
