"""Site audit: technical checks, the sitemap crawl and schema health, from stored results."""

from __future__ import annotations

from collections import Counter

from apps.analyzer.models import SchemaWatch, SitemapAudit
from apps.analyzer.services.technical_checks import latest_for_org

from ..scope import BrandScope, Query

NOT_RUN = "not run yet"
SEVERITY_ORDER = {"fail": 0, "warn": 1}
MAX_PAGES_SCANNED = 500


def _checks(scope: BrandScope) -> list:
    _run, checks = latest_for_org(scope.organization.id)
    return checks


def _latest_sitemap(scope: BrandScope) -> SitemapAudit | None:
    return (
        SitemapAudit.objects.filter(
            analysis_run__organization=scope.organization, status=SitemapAudit.Status.COMPLETE
        )
        .order_by("-created_at")
        .first()
    )


def _latest_schema(scope: BrandScope) -> SchemaWatch | None:
    return (
        SchemaWatch.objects.filter(analysis_run__organization=scope.organization, finished_at__isnull=False)
        .order_by("-created_at")
        .first()
    )


def _sitemap(audit: SitemapAudit | None) -> dict | str:
    if audit is None:
        return NOT_RUN
    return {
        "checked": audit.finished_at.date().isoformat() if audit.finished_at else None,
        "pages": audit.total_urls,
        "indexable": audit.indexed_count,
        "redirects": audit.redirect_count,
        "failed": audit.failed_count,
        "avg_ai_readiness_score": audit.avg_ai_score,
        "avg_largest_paint_ms": audit.avg_lcp_ms,
    }


def _schema(watch: SchemaWatch | None) -> dict | str:
    if watch is None:
        return NOT_RUN
    return {
        "pages": watch.total_urls,
        "healthy": watch.healthy_count,
        "warnings": watch.warn_count,
        "broken": watch.broken_count,
    }


def _worst_pages(audit: SitemapAudit | None, query: Query) -> list[dict]:
    if audit is None:
        return []
    pages = audit.pages.filter(severity__in=list(SEVERITY_ORDER))
    if query.focus:
        pages = pages.filter(path__icontains=query.focus)
    rows = sorted(
        pages[:MAX_PAGES_SCANNED], key=lambda p: (SEVERITY_ORDER.get(p.severity, 9), p.ai_score or 0)
    )
    return [
        {
            "path": page.path,
            "severity": page.severity,
            "ai_readiness_score": page.ai_score,
            "status_code": page.status_code,
            "noindex": page.is_noindex,
            "findings": (page.findings or [])[:3],
        }
        for page in rows[: query.limit]
    ]


def summary(scope: BrandScope) -> dict:
    by_status = Counter(check.status for check in _checks(scope))
    return {
        "technical_checks": dict(by_status) or NOT_RUN,
        "sitemap_audit": _sitemap(_latest_sitemap(scope)),
        "schema": _schema(_latest_schema(scope)),
    }


def detail(scope: BrandScope, query: Query) -> dict:
    audit = _latest_sitemap(scope)
    return {
        "technical_checks": [
            {"check": check.label, "status": check.status, "detail": check.detail} for check in _checks(scope)
        ]
        or NOT_RUN,
        "sitemap_audit": _sitemap(audit),
        "pages_needing_work": _worst_pages(audit, query),
        "schema": _schema(_latest_schema(scope)),
    }
