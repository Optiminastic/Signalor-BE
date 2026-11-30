"""Run a product page audit: discover product pages, fetch each through the existing
SSRF-guarded crawler, score it, and store the results."""

from __future__ import annotations

import logging
import time
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.analyzer._thread_safety import run_in_background_with_status
from apps.analyzer.pipeline.sitemap_audit import _http_get, discover_sitemap, fetch_robots
from apps.signals.models import ProductAudit, ProductAuditPage

from .discover import MAX_PRODUCTS, product_candidates
from .parse import ProductFacts, parse_product_page
from .score import is_ready, issues_for, score

logger = logging.getLogger(__name__)

AI_BOTS_CHECKED = ("GPTBot", "ClaudeBot", "PerplexityBot")
# Crawl politely: a pause between product pages, and one retry after a 429.
FETCH_PAUSE = 1.0
TOO_MANY_REQUESTS = 429
DEFAULT_RETRY_WAIT = 5.0
MAX_RETRY_WAIT = 20.0
MAX_RATE_LIMITED_IN_A_ROW = 3
# A queued or running audit older than this is treated as dead, so a new one may start.
STALE_AFTER = timedelta(minutes=30)  # 50 pages with pauses and retries stay well under this


@dataclass
class Checked:
    url: str
    facts: ProductFacts


def _retry_wait(resp) -> float:
    try:
        wait = float(resp.headers.get("retry-after") or DEFAULT_RETRY_WAIT)
    except ValueError:
        wait = DEFAULT_RETRY_WAIT
    return min(max(wait, 0), MAX_RETRY_WAIT)


class RateLimited(Exception):
    """The site still answered 429 after one polite retry."""


def fetch_html(url: str) -> str | None:
    """The page's HTML, or None. Stores behind Cloudflare/Shopify answer bursts with 429:
    wait (honouring Retry-After, capped) and retry once; still 429 raises RateLimited."""
    resp = _http_get(url)
    if resp is not None and resp.status_code == TOO_MANY_REQUESTS:
        time.sleep(_retry_wait(resp))
        resp = _http_get(url)
        if resp is not None and resp.status_code == TOO_MANY_REQUESTS:
            raise RateLimited(url)
    if resp is None or resp.status_code >= 400 or "html" not in resp.headers.get("content-type", "").lower():
        return None
    return resp.text


@dataclass
class Crawl:
    found: list[Checked]
    failed: int = 0
    rate_limited: int = 0
    stopped_early: bool = False


def _check(urls: list[str], matched: bool) -> Crawl:
    """Fetch and parse each candidate. Unmatched (sampled) URLs only count when they
    declare a Product. Stops after a few rate-limited pages in a row rather than
    hammering a site that is refusing us."""
    crawl = Crawl(found=[])
    in_a_row = 0
    for i, url in enumerate(urls):
        if len(crawl.found) >= MAX_PRODUCTS:
            break
        if i:
            time.sleep(FETCH_PAUSE)  # be polite: stores rate-limit bursts
        try:
            html = fetch_html(url)
        except RateLimited:
            crawl.rate_limited += 1
            in_a_row += 1
            if in_a_row >= MAX_RATE_LIMITED_IN_A_ROW:
                crawl.stopped_early = True
                break
            continue
        in_a_row = 0
        if html is None:
            crawl.failed += 1
            continue
        facts = parse_product_page(html)
        if matched or facts.has_schema:
            crawl.found.append(Checked(url, facts))
    return crawl


def _ai_blocked(site_url: str) -> bool:
    allowed = fetch_robots(site_url).get("allowed", {})
    return any(not allowed.get(bot, True) for bot in AI_BOTS_CHECKED)


def _rows(audit: ProductAudit, checked: list[Checked], ai_blocked: bool) -> list[ProductAuditPage]:
    counts = Counter(c.facts.description_hash for c in checked if c.facts.description_hash)
    rows = []
    for c in checked:
        f = c.facts
        issues = issues_for(f, ai_blocked=ai_blocked, duplicate=counts[f.description_hash] > 1)
        page_score = score(issues)
        rows.append(
            ProductAuditPage(
                audit=audit,
                url=c.url[:2048],
                title=f.title,
                name=f.name[:300],
                score=page_score,
                ready=is_ready(f, page_score),
                price=f.price[:40],
                currency=f.currency[:3].upper(),
                availability=f.availability[:40],
                image_count=f.images,
                issues=issues,
                description_hash=f.description_hash,
            )
        )
    return rows


RATE_LIMITED_NOTE = (
    "Found {pages}, but the site rate-limited our crawler (HTTP 429). "
    "Try again later, or ask the store to allow SignalorAuditBot."
)


def _pages(n: int) -> str:
    return f"{n} product page" if n == 1 else f"{n} product pages"


def _note(found: dict, candidates: int, products: int, crawl: Crawl, matched: bool) -> str:
    """Say exactly what happened: never "none found" when pages were found but refused."""
    if products == 0 and candidates and crawl.rate_limited:
        return RATE_LIMITED_NOTE.format(pages=_pages(candidates))
    if products == 0 and candidates and matched:
        return f"Found {_pages(candidates)}, but none could be loaded."
    if products == 0:
        return found.get("error") or "No product pages found in the sitemap."
    if crawl.stopped_early:
        return (
            f"Stopped early: the site rate-limited our crawler. {products} of {_pages(candidates)} checked."
        )
    return "" if matched else "No product URLs matched; pages were found by their Product schema."


def run_product_audit(audit_id: int) -> None:
    audit = ProductAudit.objects.get(pk=audit_id)
    ProductAudit.objects.filter(pk=audit_id).update(
        status=ProductAudit.Status.RUNNING, started_at=timezone.now()
    )
    found = discover_sitemap(audit.site_url)
    urls, matched = product_candidates(found.get("urls", []))
    crawl = _check(urls, matched)
    rows = _rows(audit, crawl.found, _ai_blocked(audit.site_url))
    with transaction.atomic():
        ProductAuditPage.objects.bulk_create(rows)
        ProductAudit.objects.filter(pk=audit_id).update(
            status=ProductAudit.Status.DONE,
            pages_checked=len(urls),
            pages_failed=crawl.failed + crawl.rate_limited,
            product_count=len(rows),
            ready_count=sum(r.ready for r in rows),
            avg_score=round(sum(r.score for r in rows) / len(rows)) if rows else None,
            note=_note(found, len(urls), len(rows), crawl, matched)[:300],
            finished_at=timezone.now(),
        )


def audit_in_progress(org) -> bool:
    active = [ProductAudit.Status.QUEUED, ProductAudit.Status.RUNNING]
    return ProductAudit.objects.filter(
        organization=org, status__in=active, created_at__gte=timezone.now() - STALE_AFTER
    ).exists()


def start_product_audit(org, site_url: str) -> ProductAudit:
    """Queue an audit and run it in the background (marked failed if it crashes)."""
    audit = ProductAudit.objects.create(organization=org, site_url=site_url)
    run_in_background_with_status(
        model_cls=ProductAudit,
        instance_id=audit.id,
        status_field="status",
        failure_value=ProductAudit.Status.FAILED,
        work=lambda: run_product_audit(audit.id),
    )
    return audit
