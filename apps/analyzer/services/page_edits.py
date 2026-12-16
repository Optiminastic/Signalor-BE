"""Applying Page Enhancer suggestions to the brand's live page, checking them, and undoing them.

The click approves one exact text for one exact block. Before writing, the live
page must still show the original text; after writing, the live page is read
again to see whether the new text landed. The store plugins report a timeout as
a failure even when the change went through, so the live page decides; when
neither text can be confirmed the edit is marked as needing a check and is never
retried blindly.
"""

from __future__ import annotations

import logging
import threading
import time
from urllib.parse import urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup
from django.db import IntegrityError, close_old_connections, transaction
from django.utils import timezone

from ..integration_resolve import resolve_store_integration_for_run
from ..models import PageEdit, PageEnhancement
from . import page_enhancer
from .page_enhancer import PageEnhancerError

logger = logging.getLogger("apps")

MAX_TEXT = 1200
Edit = PageEdit
S = PageEdit.Status


class EditRequestError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _norm(text: str) -> str:
    return " ".join((text or "").split()).lower()


def _fresh(url: str) -> str:
    """The same page with a throwaway query, so a cache doesn't hide a fresh change."""
    parts = urlparse(url)
    extra = urlencode({"signalor_check": int(time.time())})
    return urlunparse(parts._replace(query=f"{parts.query}&{extra}" if parts.query else extra))


def page_text(url: str) -> str:
    """The page's visible text, normalised. Raises PageEnhancerError when it can't be read."""
    soup = BeautifulSoup(page_enhancer._fetch_html(_fresh(url)) or b"", "lxml")
    for junk in soup(["script", "style", "noscript", "template"]):
        junk.decompose()
    return _norm(soup.get_text(" "))


def _suggestion(enh: PageEnhancement, suggestion_id: int) -> dict:
    found = next((s for s in enh.suggestions if s.get("id") == suggestion_id), None)
    if found is None:
        raise EditRequestError("That suggestion no longer exists.", 404)
    return found


def _check_request(enh: PageEnhancement, suggestion: dict, text: str) -> None:
    if enh.status != PageEnhancement.Status.READY or enh.analysis_run is None:
        raise EditRequestError("These suggestions aren't ready.", 409)
    if not text or len(text) > MAX_TEXT:
        raise EditRequestError(f"The new text must be 1 to {MAX_TEXT} characters.")
    if _norm(text) == _norm(suggestion["current"]):
        raise EditRequestError("The new text is the same as the page's current text.")
    if enh.check_passed is False and _norm(text) == _norm(suggestion["proposed"]):
        raise EditRequestError(
            "The check flagged these suggestions. Edit the text to fix the issue before applying it.", 409
        )
    run = enh.analysis_run
    if resolve_store_integration_for_run(run.organization, enh.url) is None:
        raise EditRequestError(
            "Applying changes needs WordPress or Shopify connected. You can copy the text instead.", 409
        )


def request_apply(enh: PageEnhancement, suggestion_id: int, text: str, email: str) -> tuple[PageEdit, bool]:
    """(edit, created). An edit already under way for this suggestion is returned instead."""
    suggestion = _suggestion(enh, suggestion_id)
    text = " ".join((text or suggestion["proposed"]).split())
    busy = Edit.objects.filter(
        enhancement=enh, suggestion_id=suggestion_id, status__in=Edit.IN_FLIGHT
    ).first()
    if busy:
        return busy, False
    if Edit.objects.filter(enhancement=enh, suggestion_id=suggestion_id, status=S.APPLIED).exists():
        raise EditRequestError("This change is already on the page. Undo it first to apply another.", 409)
    _check_request(enh, suggestion, text)
    try:
        with transaction.atomic():
            edit = Edit.objects.create(
                organization_id=enh.organization_id,
                enhancement=enh,
                suggestion_id=suggestion_id,
                url=enh.url,
                original_text=suggestion["current"],
                new_text=text,
                created_by=email,
            )
    except IntegrityError:
        return Edit.objects.get(
            enhancement=enh, suggestion_id=suggestion_id, status__in=Edit.IN_FLIGHT
        ), False
    start(edit.id, "apply")
    return edit, True


def request_undo(edit: PageEdit) -> PageEdit:
    if edit.status != S.APPLIED:
        raise EditRequestError("Only a change that is on the page can be undone.", 409)
    if not Edit.objects.filter(pk=edit.pk, status=S.APPLIED).update(status=S.UNDOING, error=""):
        raise EditRequestError("This change is already being updated.", 409)
    edit.refresh_from_db()
    start(edit.id, "undo")
    return edit


def start(edit_id: int, action: str) -> threading.Thread:
    thread = threading.Thread(
        target=_thread, args=(edit_id, action), daemon=True, name=f"page-edit-{edit_id}"
    )
    thread.start()
    return thread


def _thread(edit_id: int, action: str) -> None:
    close_old_connections()
    try:
        apply(edit_id) if action == "apply" else undo(edit_id)
    finally:
        close_old_connections()


def _write(edit: PageEdit, old: str, new: str) -> tuple[bool | None, str]:
    """(True ok / False refused / None unclear, message). One write, never retried."""
    from . import content_optimisation as co

    try:
        result = co.apply_element_edit(edit.enhancement.analysis_run, edit.url, old, new)
    except co.ContentOptimisationError as exc:
        return False, str(exc)
    except Exception:
        logger.exception("page edit %s: write failed", edit.id)
        return None, "Your site didn't answer clearly. Check the page before trying again."
    failed = result.get("failed") or []
    if failed:
        return False, str(failed[0].get("message") or "Your site refused the change.")
    return True, ""


def _live(url: str) -> str | None:
    try:
        return page_text(url)
    except PageEnhancerError:
        return None


def _finish(edit: PageEdit, status: str, *, live_ok: bool | None, error: str = "") -> None:
    edit.status = status
    edit.live_ok = live_ok
    edit.error = error
    now = timezone.now()
    if status == S.APPLIED and edit.applied_at is None:
        edit.applied_at = now
    if status == S.UNDONE:
        edit.undone_at = now
    edit.save(update_fields=["status", "live_ok", "error", "applied_at", "undone_at", "updated_at"])


def _settle(edit: PageEdit, outcome: tuple[bool | None, str], target: str, done: str, fallback: str) -> None:
    """Decide the result from what the live page shows, then from what the site said."""
    ok, message = outcome
    text = _live(edit.url)
    landed = text is not None and _norm(target) in text
    if landed:
        _finish(edit, done, live_ok=True)
    elif ok:
        # Saved, but caches can keep the old page for a few minutes.
        _finish(edit, done, live_ok=False if text is not None else None)
    elif ok is None:
        _finish(edit, S.UNKNOWN if done == S.APPLIED else S.APPLIED, live_ok=None, error=message)
    else:
        _finish(edit, fallback, live_ok=None, error=message)


def apply(edit_id: int) -> None:
    with transaction.atomic():
        claimed = Edit.objects.filter(pk=edit_id, status=S.QUEUED).update(status=S.APPLYING)
    if not claimed:
        return
    edit = Edit.objects.select_related("enhancement__analysis_run__organization").get(pk=edit_id)
    text = _live(edit.url)
    if text is None:
        _finish(
            edit, S.FAILED, live_ok=None, error="Couldn't open the page to check it. Nothing was changed."
        )
        return
    if _norm(edit.new_text) in text and _norm(edit.original_text) not in text:
        _finish(edit, S.APPLIED, live_ok=True)
        return
    if _norm(edit.original_text) not in text:
        _finish(
            edit,
            S.FAILED,
            live_ok=None,
            error="The page no longer shows the original text, so nothing was changed. Run the enhancer again.",
        )
        return
    _settle(edit, _write(edit, edit.original_text, edit.new_text), edit.new_text, S.APPLIED, S.FAILED)


def undo(edit_id: int) -> None:
    edit = Edit.objects.select_related("enhancement__analysis_run__organization").filter(pk=edit_id).first()
    if edit is None or edit.status != S.UNDOING:
        return
    _settle(edit, _write(edit, edit.new_text, edit.original_text), edit.original_text, S.UNDONE, S.APPLIED)


def check(edit: PageEdit) -> PageEdit:
    """Read the live page and settle an applied or unclear edit from it."""
    text = _live(edit.url)
    if text is None:
        raise EditRequestError("Couldn't open the page to check it. Try again shortly.", 502)
    new_there, old_there = _norm(edit.new_text) in text, _norm(edit.original_text) in text
    if edit.status == S.UNKNOWN:
        if new_there:
            _finish(edit, S.APPLIED, live_ok=True)
        elif old_there:
            _finish(
                edit,
                S.FAILED,
                live_ok=None,
                error="The change didn't reach the page. You can apply it again.",
            )
    elif edit.status == S.APPLIED:
        edit.live_ok = new_there
        edit.save(update_fields=["live_ok", "updated_at"])
    return edit
