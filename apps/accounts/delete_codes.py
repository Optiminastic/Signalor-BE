"""Emailed one-time codes that gate irreversible deletes (account, brand).

The browser asks for a code, the owner receives it by email, and the delete
request must carry it. The check lives here, on the server, so it cannot be
skipped by calling the API directly.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .delete_code_email import delete_code_email_html
from .models import DeletionCode

logger = logging.getLogger(__name__)

CODE_DIGITS = 6
CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5
RESEND_GAP = timedelta(seconds=30)
HOURLY_WINDOW = timedelta(hours=1)
MAX_PER_HOUR = 5

ACCOUNT_PURPOSE = "account"


def org_purpose(org_id: int) -> str:
    return f"org:{org_id}"


class CodeEmailFailed(Exception):
    """The email could not be sent (mail transport down or not configured)."""


class CodeThrottled(Exception):
    """Too many codes requested; ``retry_after`` is the wait in seconds."""

    def __init__(self, retry_after: int):
        super().__init__("Too many codes requested.")
        self.retry_after = retry_after


def _hash(email: str, purpose: str, code: str) -> str:
    message = f"{email}|{purpose}|{code}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def _check_throttle(email: str, purpose: str, now) -> None:
    sent = DeletionCode.objects.filter(email=email, purpose=purpose)
    latest = sent.order_by("-created_at").first()
    if latest and now - latest.created_at < RESEND_GAP:
        raise CodeThrottled(int((RESEND_GAP - (now - latest.created_at)).total_seconds()) + 1)
    if sent.filter(created_at__gt=now - HOURLY_WINDOW).count() >= MAX_PER_HOUR:
        raise CodeThrottled(int(HOURLY_WINDOW.total_seconds()))


def issue_code(email: str, purpose: str) -> str:
    """Create a fresh code for ``email`` and ``purpose``; older ones stop working."""
    now = timezone.now()
    with transaction.atomic():
        _check_throttle(email, purpose, now)
        DeletionCode.objects.filter(email=email, purpose=purpose, consumed_at__isnull=True).update(
            consumed_at=now
        )
        code = f"{secrets.randbelow(10**CODE_DIGITS):0{CODE_DIGITS}d}"
        DeletionCode.objects.create(
            email=email, purpose=purpose, code_hash=_hash(email, purpose, code), expires_at=now + CODE_TTL
        )
    return code


def discard_code(email: str, purpose: str) -> None:
    """Remove the newest unspent code, so one that was never delivered neither
    works nor counts against the hourly cap."""
    row = (
        DeletionCode.objects.filter(email=email, purpose=purpose, consumed_at__isnull=True)
        .order_by("-created_at")
        .first()
    )
    if row is not None:
        row.delete()


def verify_and_consume(email: str, purpose: str, code: str) -> bool:
    """True once, for the right unexpired code; every wrong guess counts against it."""
    code = (code or "").strip()
    now = timezone.now()
    with transaction.atomic():
        row = (
            DeletionCode.objects.select_for_update()
            .filter(email=email, purpose=purpose, consumed_at__isnull=True, expires_at__gt=now)
            .order_by("-created_at")
            .first()
        )
        if row is None or row.attempts >= MAX_ATTEMPTS:
            return False
        row.attempts += 1
        matches = hmac.compare_digest(row.code_hash, _hash(email, purpose, code))
        if matches:
            row.consumed_at = now
        row.save(update_fields=["attempts", "consumed_at"])
        return matches


def send_code_email(email: str, code: str, what: str) -> None:
    """Email the code. ``what`` finishes 'to delete ...', e.g. 'your account'.

    Raises ``CodeEmailFailed`` when nothing was sent: Django's mail backends report
    failure by returning 0 (the Resend backend never raises), and a code nobody
    received must not be reported as sent.
    """
    minutes = int(CODE_TTL.total_seconds() // 60)
    delivered = send_mail(
        subject="Your signalor.ai deletion code",
        message=(
            f"Your signalor.ai code to delete {what} is {code}.\n"
            f"It expires in {minutes} minutes and works once.\n\n"
            "If you didn't ask to delete anything, ignore this email and change your "
            "sign-in method: someone may have access to your account."
        ),
        from_email=None,
        recipient_list=[email],
        html_message=delete_code_email_html(code, what, minutes),
    )
    if not delivered:
        logger.error("deletion code email was not sent purpose-for=%s", what)
        raise CodeEmailFailed(what)
    logger.info("deletion code emailed purpose-for=%s", what)
