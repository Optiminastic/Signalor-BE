"""Hand the analysis's in-memory results to the background Actions job.

The crawled pages (and the check results built from them) only exist in the
analysis job's memory. They are kept in the shared cache (Redis) for an hour,
keyed by run: fast, no database growth, and they clean themselves up. If they
have expired, the Actions job reports that instead of guessing.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields

from bs4 import BeautifulSoup
from django.core.cache import cache

from ...pipeline.crawler import CrawlResult

TTL_SECONDS = 60 * 60
_KEY = "pipeline:actions_ctx:{run_id}"


@dataclass
class ActionsContext:
    """Everything the Actions phase needs from the analysis phase."""

    crawl: CrawlResult
    additional_crawls: list[CrawlResult]
    content_details: dict
    schema_details: dict
    eeat_details: dict
    technical_details: dict
    # The checks' own 0-100 values: only used to rank and suppress tasks.
    pillar_scores: dict[str, float]
    page_scores_data: list[dict]
    siteone_report: dict | None
    industry: str
    extra: dict = field(default_factory=dict)


def _crawl_to_dict(c: CrawlResult) -> dict:
    return {
        "url": c.url,
        "status_code": c.status_code,
        "html": c.html,
        "text": c.text,
        "internal_links": list(c.internal_links or []),
        "load_time": c.load_time,
        "error": c.error,
        "is_https": c.is_https,
    }


def _crawl_from_dict(d: dict) -> CrawlResult:
    html = d.get("html") or ""
    return CrawlResult(
        url=d["url"],
        status_code=d.get("status_code", 0),
        html=html,
        soup=BeautifulSoup(html, "html.parser") if html else None,
        text=d.get("text") or "",
        internal_links=d.get("internal_links") or [],
        load_time=d.get("load_time") or 0.0,
        error=d.get("error") or "",
        is_https=bool(d.get("is_https")),
    )


def save(run_id: int, ctx: ActionsContext) -> None:
    # Field by field, not asdict(): that would deep-copy each crawl's parsed soup.
    data = {f.name: getattr(ctx, f.name) for f in fields(ctx)} | {
        "crawl": _crawl_to_dict(ctx.crawl),
        "additional_crawls": [_crawl_to_dict(c) for c in ctx.additional_crawls],
    }
    cache.set(_KEY.format(run_id=run_id), data, TTL_SECONDS)


def load(run_id: int) -> ActionsContext | None:
    """The saved context, or None when it expired (or was never saved)."""
    data = cache.get(_KEY.format(run_id=run_id))
    if not data:
        return None
    return ActionsContext(
        **{k: v for k, v in data.items() if k not in ("crawl", "additional_crawls")},
        crawl=_crawl_from_dict(data["crawl"]),
        additional_crawls=[_crawl_from_dict(c) for c in data["additional_crawls"]],
    )


def clear(run_id: int) -> None:
    cache.delete(_KEY.format(run_id=run_id))
