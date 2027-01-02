"""Seven days of full results for an account that has not paid, then the normal locks return.

It opens what the account may see, never what it may spend: the free analysis keeps its limits
(they ask ``result_access.has_full_access``), and the tools that use AI credits stay locked.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from .free_grant import site_key
from .models import ResultPreview

PREVIEW_DAYS = 7


def start(email: str | None, url: str) -> None:
    """Begin the account's preview with its first analysis. Does nothing when the account or the
    website already had one."""
    normalized, site = (email or "").strip().lower(), site_key(url)
    if not normalized or not site:
        return
    try:
        with transaction.atomic():
            ResultPreview.objects.create(email=normalized, site=site)
    except IntegrityError:
        return


def ends_at(email: str | None) -> datetime | None:
    """When the account's running preview ends; None when it has none or it is over."""
    normalized = (email or "").strip().lower()
    preview = ResultPreview.objects.filter(email=normalized).first() if normalized else None
    if preview is None:
        return None
    end = preview.started_at + timedelta(days=PREVIEW_DAYS)
    return end if end > timezone.now() else None
