"""Page Enhancer jobs: write suggestions for a page in the background and keep them."""

from __future__ import annotations

import logging
import threading
from datetime import timedelta

from django.db import close_old_connections
from django.utils import timezone

from core.llm import usage

from ..models import AnalysisRun, PageEnhancement
from . import page_enhancer
from .page_enhancer import PageEnhancerError

logger = logging.getLogger("apps")

# A run still "working" after this long is treated as lost (the worker died).
STALE_AFTER = timedelta(minutes=10)
FAILED_MESSAGE = "The agent couldn't suggest changes right now. Try again."


class EnhanceRequestError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def request_enhancement(run: AnalysisRun, url: str, email: str) -> tuple[PageEnhancement, bool]:
    """(enhancement, created). A run already working on the same page is returned, not repeated."""
    url = (url or "").strip()
    if not url:
        raise EnhanceRequestError("Pick a page to improve.")
    if not page_enhancer.is_brand_page(run, url):
        raise EnhanceRequestError("Pick a page on this brand's own site.")
    working = PageEnhancement.objects.filter(
        organization_id=run.organization_id,
        url=url,
        status=PageEnhancement.Status.WORKING,
        created_at__gte=timezone.now() - STALE_AFTER,
    ).first()
    if working:
        return working, False
    enh = PageEnhancement.objects.create(
        organization_id=run.organization_id, analysis_run=run, url=url, created_by=email
    )
    start(enh.id)
    return enh, True


def start(enh_id: int) -> threading.Thread:
    thread = threading.Thread(target=_thread, args=(enh_id,), daemon=True, name=f"page-enhance-{enh_id}")
    thread.start()
    return thread


def _thread(enh_id: int) -> None:
    close_old_connections()
    try:
        generate(enh_id)
    finally:
        close_old_connections()


def generate(enh_id: int) -> None:
    enh = PageEnhancement.objects.select_related("analysis_run__organization").filter(pk=enh_id).first()
    if enh is None or enh.status != PageEnhancement.Status.WORKING or enh.analysis_run is None:
        return
    try:
        with usage.for_run(enh.analysis_run, feature="fixes"):
            result = page_enhancer.enhance_page(enh.analysis_run, enh.url)
    except PageEnhancerError as exc:
        _fail(enh, str(exc))
        return
    except Exception:
        logger.exception("page enhancer failed for enhancement %s", enh_id)
        _fail(enh, FAILED_MESSAGE)
        return
    enh.title = (result.get("title") or "")[:300]
    enh.suggestions = result.get("suggestions") or []
    enh.check_passed = result.get("check_passed")
    enh.check_issues = result.get("check_issues") or []
    enh.status = PageEnhancement.Status.READY
    enh.save(update_fields=["title", "suggestions", "check_passed", "check_issues", "status", "updated_at"])


def _fail(enh: PageEnhancement, message: str) -> None:
    enh.status = PageEnhancement.Status.FAILED
    enh.error = message
    enh.save(update_fields=["status", "error", "updated_at"])


def expire_stale(org_id: int) -> None:
    """Mark runs whose worker died as failed, so the page doesn't wait forever."""
    PageEnhancement.objects.filter(
        organization_id=org_id,
        status=PageEnhancement.Status.WORKING,
        created_at__lt=timezone.now() - STALE_AFTER,
    ).update(status=PageEnhancement.Status.FAILED, error=FAILED_MESSAGE)
