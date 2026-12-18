"""Console session tokens for staff users.

A token is a Django-signed, timestamped blob carrying the user's pk and their
session auth hash (derived from the password hash). Consequences:

* Expiry is enforced on every request (``ADMIN_CONSOLE_TOKEN_TTL_SECONDS``).
* Changing the user's password, or removing ``is_staff`` / ``is_active``,
  revokes every outstanding token immediately.
* Nothing is stored server-side, so app instances stay stateless.

The admin frontend keeps the token in an httpOnly cookie and only ever sends it
from its own server, never from browser JavaScript.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.core import signing
from django.utils import timezone
from django.utils.crypto import constant_time_compare

SALT = "admin_console.token.v1"
DEFAULT_TTL_SECONDS = 12 * 60 * 60


def token_ttl_seconds() -> int:
    return int(getattr(settings, "ADMIN_CONSOLE_TOKEN_TTL_SECONDS", DEFAULT_TTL_SECONDS))


def is_console_staff(user) -> bool:
    return bool(user is not None and getattr(user, "is_active", False) and getattr(user, "is_staff", False))


def issue_token(user) -> str:
    return signing.dumps({"u": user.pk, "h": user.get_session_auth_hash()}, salt=SALT, compress=True)


def mark_signed_in(user) -> None:
    """Record the sign-in time (the console's "Last sign-in" column). It also retires any
    emailed sign-in link issued before now, since a link is tied to the previous value."""
    user.last_login = timezone.now()
    get_user_model().objects.filter(pk=user.pk).update(last_login=user.last_login)


def resolve_token(token: str):
    """The staff user a token belongs to, or None if invalid/expired/revoked."""
    try:
        payload = signing.loads(token, salt=SALT, max_age=token_ttl_seconds())
    except (signing.BadSignature, signing.SignatureExpired):
        return None
    if not isinstance(payload, dict):
        return None
    user = get_user_model().objects.filter(pk=payload.get("u")).first()
    if not is_console_staff(user):
        return None
    if not constant_time_compare(str(payload.get("h", "")), user.get_session_auth_hash()):
        return None
    return user


def authenticate_staff(identifier: str, password: str):
    """Check console credentials. Accepts a username or an email.

    Returns the user only when the password is right AND the account is active
    staff; otherwise None, so callers can return one generic error.
    """
    identifier = (identifier or "").strip()
    if not identifier or not password:
        return None
    username = identifier
    if "@" in identifier:
        match = get_user_model().objects.filter(email__iexact=identifier).first()
        if match is None:
            # Still run a hash so response time doesn't reveal unknown emails.
            get_user_model()().set_password(password)
            return None
        username = match.get_username()
    user = authenticate(username=username, password=password)
    return user if is_console_staff(user) else None
