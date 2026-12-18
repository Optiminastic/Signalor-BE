"""Staff sign-in with Google ("Continue with Google" on the console).

The console page shows Google's own sign-in button, which hands the browser a
Google-signed ID token. That token comes here and is checked against Google's
keys: signature, expiry, issuer, and that it was issued to one of OUR client ids
(``ADMIN_CONSOLE_GOOGLE_CLIENT_IDS``). Without the client-id check, a token that
some other site received for the same person could be replayed here.

Google only proves who the person is. Whether they get in is still decided by the
staff row: an active staff account with that exact email, same as a password login.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from google.auth import exceptions as google_exceptions
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from .tokens import is_console_staff

logger = logging.getLogger(__name__)


class GoogleLoginUnavailable(Exception):
    """Google sign-in is switched off, or Google's keys could not be fetched."""


def is_enabled() -> bool:
    return bool(settings.ADMIN_CONSOLE_GOOGLE_CLIENT_IDS)


def verified_email(credential: str) -> str | None:
    """The Google-verified email in ``credential``, or None if the token is not good."""
    if not is_enabled():
        raise GoogleLoginUnavailable("Google sign-in is not set up.")
    if not credential:
        return None
    try:
        claims = google_id_token.verify_oauth2_token(
            credential, google_requests.Request(), audience=list(settings.ADMIN_CONSOLE_GOOGLE_CLIENT_IDS)
        )
    except google_exceptions.TransportError as exc:
        logger.warning("Console Google sign-in: could not reach Google: %s", exc)
        raise GoogleLoginUnavailable("Could not reach Google.") from exc
    except (ValueError, google_exceptions.GoogleAuthError):
        return None
    if claims.get("email_verified") is not True:
        return None
    return (claims.get("email") or "").strip().lower() or None


def staff_for_email(email: str):
    """The active staff account with exactly this email, or None."""
    user = get_user_model().objects.filter(email__iexact=email).first()
    return user if is_console_staff(user) else None
