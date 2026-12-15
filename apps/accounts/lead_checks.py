"""Shared validation and anti-spam checks for the public lead forms.

The lead forms are AllowAny, so bots post to them directly. These helpers stay
small and stateless (except ``is_recent_duplicate``) so each form view can pick
the checks it needs:

- ``normalize_website``: a real public domain, not "asdf" or an IP.
- ``looks_like_spam_text``: links / markup in fields that should hold plain words.
- ``is_bot_submission``: hidden honeypot field filled, or the form was submitted
  faster than a person can fill it in.

A bot caught by ``is_bot_submission`` gets the normal success response and
nothing is saved or emailed, so it has no signal to adapt to.
"""

from __future__ import annotations

import re
from datetime import timedelta
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import URLValidator
from django.db.models import Model
from django.utils import timezone

_url_validator = URLValidator(schemes=["http", "https"])

# Name of the hidden input the website renders off-screen. People never see it,
# so any value in it came from a bot that fills every field.
HONEYPOT_FIELD = "company_url"
# Milliseconds between the form rendering and the submit click, sent by the page.
ELAPSED_FIELD = "elapsed_ms"
# Nobody reads and fills a multi-field form in under three seconds.
MIN_FILL_MS = 3000

_LINK_RE = re.compile(r"(https?://|www\.|\[url|<\s*a\s)", re.IGNORECASE)
_MARKUP_RE = re.compile(r"[<>{}]")
_LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)

# Throwaway inboxes that only ever appear on spam submissions.
DISPOSABLE_EMAIL_DOMAINS = frozenset(
    {
        "10minutemail.com",
        "guerrillamail.com",
        "mailinator.com",
        "maildrop.cc",
        "sharklasers.com",
        "temp-mail.org",
        "tempmail.com",
        "throwawaymail.com",
        "trashmail.com",
        "yopmail.com",
        "getnada.com",
        "dispostable.com",
        "fakeinbox.com",
        "mailnesia.com",
        "mintemail.com",
        "emailondeck.com",
    }
)


def normalize_website(raw: str) -> str:
    """Accept 'acme.com' or 'https://acme.com/'; return a validated http(s) URL.

    Raises DjangoValidationError if the result isn't a public-looking URL.
    """
    value = (raw or "").strip()
    if not value:
        raise DjangoValidationError("Website URL is required.")
    if "://" not in value:
        value = f"https://{value}"
    _url_validator(value)
    host = urlsplit(value).hostname or ""
    # URLValidator accepts "localhost" and bare IPs; a lead form wants a domain.
    if "." not in host or host.replace(".", "").isdigit():
        raise DjangoValidationError("Enter a valid website URL.")
    return value


def count_links(text: str) -> int:
    return len(_LINK_RE.findall(text or ""))


def looks_like_spam_text(text: str) -> bool:
    """True for a short plain-text field (a name) that carries links or markup."""
    return bool(_LINK_RE.search(text or "") or _MARKUP_RE.search(text or ""))


def has_letter(text: str) -> bool:
    return bool(_LETTER_RE.search(text or ""))


def is_disposable_email(email: str) -> bool:
    domain = (email or "").rsplit("@", 1)[-1].strip().lower()
    return domain in DISPOSABLE_EMAIL_DOMAINS


def _elapsed_ms(data) -> int | None:
    try:
        return int(data.get(ELAPSED_FIELD))
    except (TypeError, ValueError):
        return None


def is_bot_submission(data) -> bool:
    """Honeypot filled, or no / too-short fill time. ``data`` is request.data."""
    if str(data.get(HONEYPOT_FIELD) or "").strip():
        return True
    elapsed = _elapsed_ms(data)
    return elapsed is None or elapsed < MIN_FILL_MS


def is_recent_duplicate(model: type[Model], email: str, hours: int = 24) -> bool:
    """True when ``email`` already submitted ``model`` within the last ``hours``."""
    if not email:
        return False
    since = timezone.now() - timedelta(hours=hours)
    return model.objects.filter(email__iexact=email, created_at__gte=since).exists()
