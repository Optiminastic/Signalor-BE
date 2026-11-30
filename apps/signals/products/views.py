"""Shopping > Product pages endpoints (scoped like every run endpoint)."""

from __future__ import annotations

from collections import Counter, defaultdict

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.analyzer.views._shared import _scoped_run
from apps.signals.models import ProductAudit
from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from .run import audit_in_progress, start_product_audit
from .score import ISSUES

TOP_ISSUES = 8


def _issue(code: str) -> dict:
    deduction, label, fix = ISSUES[code]
    return {"code": code, "label": label, "fix": fix, "deduction": deduction}


def _page(p) -> dict:
    return {
        "url": p.url,
        "name": p.name or p.title,
        "score": p.score,
        "ready": p.ready,
        "price": p.price,
        "currency": p.currency,
        "availability": p.availability,
        "issues": [_issue(c) for c in p.issues if c in ISSUES],
    }


def _summary(audit: ProductAudit) -> dict:
    pages = list(audit.pages.order_by("score", "url"))
    counts = Counter(code for p in pages for code in p.issues if code in ISSUES)
    groups: dict[str, list[str]] = defaultdict(list)
    for p in pages:
        if p.description_hash and "duplicate_description" in p.issues:
            groups[p.description_hash].append(p.url)
    return {
        "id": audit.id,
        "status": audit.status,
        "note": audit.note,
        "error": audit.error,
        "started_at": audit.started_at,
        "finished_at": audit.finished_at,
        "product_count": audit.product_count,
        "ready_count": audit.ready_count,
        "avg_score": audit.avg_score,
        "pages_failed": audit.pages_failed,
        "missing_schema": counts.get("no_schema", 0),
        "top_issues": [{**_issue(code), "count": n} for code, n in counts.most_common(TOP_ISSUES)],
        "duplicates": [urls for urls in groups.values() if len(urls) > 1],
        "pages": [_page(p) for p in pages],
    }


def _org(request, slug):
    run, err = _scoped_run(request, slug)
    if err is not None:
        return None, None, err
    if run.organization is None:
        return (
            None,
            None,
            Response({"detail": "Run has no organization."}, status=status.HTTP_400_BAD_REQUEST),
        )
    return run, run.organization, None


class ProductAuditView(APIView):
    """GET runs/s/<slug>/products/ - the latest product page audit (null if none)."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        _run, org, err = _org(request, slug)
        if err is not None:
            return err
        audit = ProductAudit.objects.filter(organization=org).order_by("-created_at").first()
        return Response({"audit": _summary(audit) if audit else None})


class ProductAuditStartView(APIView):
    """POST runs/s/<slug>/products/audit/ - start an audit in the background."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run, org, err = _org(request, slug)
        if err is not None:
            return err
        if audit_in_progress(org):
            return Response({"detail": "An audit is already running."}, status=status.HTTP_409_CONFLICT)
        audit = start_product_audit(org, org.url or run.url)
        return Response({"id": audit.id, "status": audit.status}, status=status.HTTP_202_ACCEPTED)
