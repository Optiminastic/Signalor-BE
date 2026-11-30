"""Run a product page audit: discover product pages, fetch each through the existing
SSRF-guarded crawler, score it, and store the results."""

from __future__ import annotations

import logging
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
# A queued or running audit older than this is treated as dead, so a new one may start.
STALE_AFTER = timedelta(minutes=30)


@dataclass
class Checked:
    url: str
    facts: ProductFacts


def fetch_html(url: str) -> str | None:
    resp = _http_get(url)
    if resp is None or resp.status_code >= 400 or "html" not in resp.headers.get("content-type", "").lower():
        return None
    return resp.text


def _check(urls: list[str], matched: bool) -> tuple[list[Checked], int]:
    """Fetch and parse each candidate. Unmatched (sampled) URLs only count when they
    declare a Product."""
    found: list[Checked] = []
    failed = 0
    for url in urls:
        if len(found) >= MAX_PRODUCTS:
            break
        html = fetch_html(url)
        if html is None:
            failed += 1
            continue
        facts = parse_product_page(html)
        if matched or facts.has_schema:
            found.append(Checked(url, facts))
    return found, failed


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


def _note(found: dict, products: int, matched: bool) -> str:
    if products:
        return "" if matched else "No product URLs matched; pages were found by their Product schema."
    return found.get("error") or "No product pages found in the sitemap."


def run_product_audit(audit_id: int) -> None:
    audit = ProductAudit.objects.get(pk=audit_id)
    ProductAudit.objects.filter(pk=audit_id).update(
        status=ProductAudit.Status.RUNNING, started_at=timezone.now()
    )
    found = discover_sitemap(audit.site_url)
    urls, matched = product_candidates(found.get("urls", []))
    checked, failed = _check(urls, matched)
    rows = _rows(audit, checked, _ai_blocked(audit.site_url))
    with transaction.atomic():
        ProductAuditPage.objects.bulk_create(rows)
        ProductAudit.objects.filter(pk=audit_id).update(
            status=ProductAudit.Status.DONE,
            pages_checked=len(urls),
            pages_failed=failed,
            product_count=len(rows),
            ready_count=sum(r.ready for r in rows),
            avg_score=round(sum(r.score for r in rows) / len(rows)) if rows else None,
            note=_note(found, len(rows), matched)[:300],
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
