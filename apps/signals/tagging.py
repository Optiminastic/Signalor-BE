"""Tags on the links Signalor places, so a click is credited to the exact placement
(Signals epic, Feature 3).

A tagged link carries UTMs any analytics tool understands, plus ``sg``: a signed
placement token. The signature means a visitor can replay a real tag but cannot
invent credit for a placement that doesn't exist.

Pure apart from Django's signing key; no database.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from django.core import signing

PLACEMENT_PARAM = "sg"
_SALT = "signals.placement"
_SIGNER = signing.Signer(salt=_SALT, sep=".")

# Token prefix -> ledger source. Short, so the tag stays a short URL parameter.
_SOURCES = {"gt": "growth_task"}
_PREFIXES = {source: prefix for prefix, source in _SOURCES.items()}


def placement_token(source: str, source_id: int) -> str:
    """A signed token for one placement, e.g. "gt812.<signature>"."""
    prefix = _PREFIXES.get(source)
    if prefix is None:
        raise ValueError(f"no placement prefix for source {source!r}")
    return _SIGNER.sign(f"{prefix}{int(source_id)}")


def resolve_placement(token: str) -> str | None:
    """The ledger action id ("growth_task:812") a token names, or None when it was
    tampered with, forged or isn't a placement token at all."""
    try:
        value = _SIGNER.unsign(token or "")
    except signing.BadSignature:
        return None
    prefix, digits = value[:2], value[2:]
    source = _SOURCES.get(prefix)
    if source is None or not digits.isdigit():
        return None
    return f"{source}:{int(digits)}"


def tag_link(url: str, *, token: str, source_site: str) -> str:
    """``url`` with the placement tag and UTMs added. Keeps the link's own query and
    fragment; UTMs the brand already set are left alone. Empty in, empty out."""
    if not url:
        return ""
    parts = urlparse(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    host = urlparse(source_site).netloc.lower().removeprefix("www.") or source_site
    for key, value in (
        ("utm_source", host),
        ("utm_medium", "referral"),
        ("utm_campaign", "signalor"),
    ):
        query.setdefault(key, value)
    query[PLACEMENT_PARAM] = token
    return urlunparse(parts._replace(query=urlencode(query)))
