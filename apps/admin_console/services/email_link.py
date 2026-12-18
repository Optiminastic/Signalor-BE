"""Staff sign-in with an emailed link ("Continue with email" on the console).

The person types their email; if it belongs to active staff, we email a link that
signs them in. Nothing tells the requester whether the email is staff: the answer
is the same either way, so the form can't be used to find out who is on the team.

A link is a Django-signed blob carrying the user's pk, their session auth hash
(password-derived) and their last sign-in time. So a link:

* expires after ``LINK_TTL_SECONDS``;
* works once: redeeming it records a new sign-in time, which no longer matches;
* dies early if the password changes, any other sign-in happens, or access is removed.

The link opens a page with a "Continue" button rather than signing in on open, so a
mail scanner that follows links can't use it up.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.mail import send_mail
from django.db import transaction
from django.utils.crypto import constant_time_compare

from .tokens import is_console_staff, mark_signed_in

logger = logging.getLogger(__name__)

SALT = "admin_console.email_link.v1"
LINK_TTL_SECONDS = 15 * 60


def _signed_in_stamp(user) -> str:
    return user.last_login.isoformat() if user.last_login else ""


def make_token(user) -> str:
    payload = {"u": user.pk, "h": user.get_session_auth_hash(), "l": _signed_in_stamp(user)}
    return signing.dumps(payload, salt=SALT, compress=True)


def send_link(email: str) -> None:
    """Email a sign-in link if ``email`` is active staff; otherwise do nothing, quietly."""
    email = (email or "").strip()
    user = get_user_model().objects.filter(email__iexact=email).first() if email else None
    if not is_console_staff(user):
        return
    link = f"{settings.ADMIN_CONSOLE_URL}/login/link?token={make_token(user)}"
    minutes = LINK_TTL_SECONDS // 60
    try:
        send_mail(
            "Your sign-in link for the SignalorAI admin console",
            (
                "Use this link to sign in to the SignalorAI admin console. "
                f"It works once and expires in {minutes} minutes:\n{link}\n\n"
                "If you didn't ask for it, ignore this email. Nobody can sign in without it."
            ),
            None,
            [user.email],
        )
    except Exception:  # noqa: BLE001 - the requester sees the same answer either way
        logger.warning("Console sign-in link email failed for user %s", user.pk, exc_info=True)


def _matches(payload, user) -> bool:
    return (
        is_console_staff(user)
        and constant_time_compare(str(payload.get("h", "")), user.get_session_auth_hash())
        and constant_time_compare(str(payload.get("l", "")), _signed_in_stamp(user))
    )


def redeem(token: str):
    """The staff user a still-valid link belongs to, now signed in; else None."""
    try:
        payload = signing.loads(token or "", salt=SALT, max_age=LINK_TTL_SECONDS)
    except (signing.BadSignature, signing.SignatureExpired):
        return None
    if not isinstance(payload, dict):
        return None
    with transaction.atomic():
        # Locked so two tabs opening the same link can't both use it.
        user = get_user_model().objects.select_for_update().filter(pk=payload.get("u")).first()
        if user is None or not _matches(payload, user):
            return None
        mark_signed_in(user)
    return user
