"""Turning a request into anonymous, non-personal facts. The IP address and user
agent are used here and then dropped; nothing in this module stores them."""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from datetime import date

from django.core.cache import cache

from apps.analyzer.crawler_bots import detect_bot

logger = logging.getLogger(__name__)

SALT_TTL_SECONDS = 26 * 3600  # a little over a day, so a salt never lives into day three
_fallback_salts: dict[str, str] = {}

_GENERIC_BOT = re.compile(r"bot|crawl|spider|slurp|headless|preview|monitor|lighthouse|pingdom", re.I)
_TABLET = re.compile(r"ipad|tablet", re.I)
_MOBILE = re.compile(r"mobi|iphone|android", re.I)
_BROWSERS = (
    ("Edg/", "Edge"),
    ("OPR/", "Opera"),
    ("SamsungBrowser", "Samsung"),
    ("Firefox/", "Firefox"),
    ("Chrome/", "Chrome"),
    ("Safari/", "Safari"),
)


def daily_salt(day: date) -> str:
    """A random salt for the UTC day, shared through the cache and expiring after a
    day. ``add`` is atomic, so racing workers all end up with the first one written.
    If the cache is down or keeps nothing, a per-process salt is used (visits may
    split across workers that day)."""
    key = f"signals:salt:{day.isoformat()}"
    candidate = secrets.token_hex(16)
    try:
        cache.add(key, candidate, SALT_TTL_SECONDS)
        shared = cache.get(key)
    except Exception:  # noqa: BLE001 - analytics must not fail on a cache outage
        logger.warning("signals: cache unavailable for the daily salt; using a per-process salt")
        shared = None
    return shared or _fallback_salts.setdefault(key, candidate)


def visitor_hash(salt: str, site_id: int, ip: str, user_agent: str) -> str:
    return hashlib.sha256(f"{salt}|{site_id}|{ip}|{user_agent}".encode()).hexdigest()


def is_bot(user_agent: str) -> bool:
    """Crawlers, AI bots (already counted by Crawler Logs) and headless tools."""
    return not user_agent or bool(detect_bot(user_agent)) or bool(_GENERIC_BOT.search(user_agent))


def device(user_agent: str) -> str:
    if _TABLET.search(user_agent):
        return "tablet"
    return "mobile" if _MOBILE.search(user_agent) else "desktop"


def browser(user_agent: str) -> str:
    return next((name for marker, name in _BROWSERS if marker in user_agent), "Other")


def country(header_value: str) -> str:
    """A two-letter country from the edge's header (e.g. Cloudflare's CF-IPCountry), or ""."""
    value = (header_value or "").strip().upper()
    return value if re.fullmatch(r"[A-Z]{2}", value) and value != "XX" else ""
