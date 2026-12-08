"""Remaining credit at the paid APIs Signalor depends on.

Each provider is a small adapter: ``fetch(http)`` calls the provider's own
balance endpoint with our key and ``parse(payload)`` turns the reply into a
``Balance``. ``http`` is injected so tests never touch the network. Keys are
read from settings/env and never appear in the result. Results are cached so
opening the page does not hammer the providers.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger("apps")

CACHE_KEY = "admin_console:provider_balances:v1"
CACHE_SECONDS = 10 * 60
TIMEOUT_SECONDS = 6

Http = Callable[..., requests.Response]


@dataclass
class Balance:
    key: str
    label: str
    configured: bool
    status: str  # ok | warn | down | unknown | unconfigured
    summary: str = ""
    remaining: float | None = None
    limit: float | None = None
    unit: str = ""  # "usd", "credits", "searches"
    detail: str = ""
    dashboard: str = ""


def _level(remaining: float, warn: float, down: float) -> str:
    return "down" if remaining <= down else "warn" if remaining <= warn else "ok"


# ── OpenRouter: all LLM calls go through it ─────────────────────────────


def parse_openrouter(payload: dict) -> Balance:
    data = payload.get("data") or {}
    total = float(data.get("total_credits") or 0)
    used = float(data.get("total_usage") or 0)
    left = round(total - used, 2) + 0.0
    return Balance(
        "openrouter",
        "OpenRouter (all AI models)",
        True,
        _level(left, 50, 10),
        f"${left:,.2f} left of ${total:,.2f}",
        left,
        total,
        "usd",
        dashboard="https://openrouter.ai/settings/credits",
    )


def fetch_openrouter(http: Http) -> Balance | None:
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        return None
    reply = http(
        "https://openrouter.ai/api/v1/credits",
        headers={"Authorization": f"Bearer {key}"},
        timeout=TIMEOUT_SECONDS,
    )
    reply.raise_for_status()
    return parse_openrouter(reply.json())


# ── DataForSEO: keywords, backlinks, SERP ───────────────────────────────


def parse_dataforseo(payload: dict) -> Balance:
    result = ((payload.get("tasks") or [{}])[0].get("result") or [{}])[0]
    # Rounding to cents, then ``+ 0.0``, turns a tiny negative (e.g. -0.003) into 0.0, never "$-0.00".
    left = round(float((result.get("money") or {}).get("balance") or 0), 2) + 0.0
    return Balance(
        "dataforseo",
        "DataForSEO (keywords, backlinks)",
        True,
        _level(left, 25, 5),
        f"${left:,.2f} balance",
        left,
        None,
        "usd",
        dashboard="https://app.dataforseo.com/",
    )


def fetch_dataforseo(http: Http) -> Balance | None:
    login, password = getattr(settings, "DATAFORSEO_LOGIN", ""), getattr(settings, "DATAFORSEO_PASSWORD", "")
    if not (login and password):
        return None
    reply = http(
        "https://api.dataforseo.com/v3/appendix/user_data", auth=(login, password), timeout=TIMEOUT_SECONDS
    )
    reply.raise_for_status()
    return parse_dataforseo(reply.json())


# ── Hunter: outreach contact finding ────────────────────────────────────


def parse_hunter(payload: dict) -> Balance:
    searches = ((payload.get("data") or {}).get("requests") or {}).get("searches") or {}
    available = float(searches.get("available") or 0)
    used = float(searches.get("used") or 0)
    left = max(0.0, available - used)
    return Balance(
        "hunter",
        "Hunter (outreach contacts)",
        True,
        _level(left, 50, 5),
        f"{left:,.0f} of {available:,.0f} searches left this month",
        left,
        available,
        "searches",
        dashboard="https://hunter.io/usage",
    )


def fetch_hunter(http: Http) -> Balance | None:
    key = getattr(settings, "HUNTER_API_KEY", "")
    if not key:
        return None
    reply = http("https://api.hunter.io/v2/account", headers={"X-API-KEY": key}, timeout=TIMEOUT_SECONDS)
    reply.raise_for_status()
    return parse_hunter(reply.json())


# ── ScrapingBee: page fetching for analyses ─────────────────────────────


def parse_scrapingbee(payload: dict) -> Balance:
    limit = float(payload.get("max_api_credit") or 0)
    used = float(payload.get("used_api_credit") or 0)
    left = max(0.0, limit - used)
    share = left / limit if limit else 0
    status = "down" if share <= 0.02 else "warn" if share <= 0.10 else "ok"
    return Balance(
        "scrapingbee",
        "ScrapingBee (page fetching)",
        True,
        status,
        f"{left:,.0f} of {limit:,.0f} credits left",
        left,
        limit,
        "credits",
        dashboard="https://app.scrapingbee.com/",
    )


def fetch_scrapingbee(http: Http) -> Balance | None:
    key = getattr(settings, "SCRAPER_API_KEY", "")
    if not key or getattr(settings, "SCRAPER_API_PROVIDER", "scrapingbee") != "scrapingbee":
        return None
    reply = http("https://app.scrapingbee.com/api/v1/usage", params={"api_key": key}, timeout=TIMEOUT_SECONDS)
    reply.raise_for_status()
    return parse_scrapingbee(reply.json())


PROVIDERS: list[tuple[str, str, Callable[[Http], Balance | None]]] = [
    ("openrouter", "OpenRouter (all AI models)", fetch_openrouter),
    ("dataforseo", "DataForSEO (keywords, backlinks)", fetch_dataforseo),
    ("hunter", "Hunter (outreach contacts)", fetch_hunter),
    ("scrapingbee", "ScrapingBee (page fetching)", fetch_scrapingbee),
]

# Used by the product but with no balance API we can read with its key.
NO_BALANCE_API = [
    (
        "apollo",
        "Apollo (outreach contacts)",
        "APOLLO_API_KEY",
        "https://app.apollo.io/#/settings/plans/billing",
    ),
    ("resend", "Resend (email)", "RESEND_API_KEY", "https://resend.com/settings/billing"),
]


def _check(key: str, label: str, fetch, http: Http) -> Balance:
    try:
        result = fetch(http)
    except requests.HTTPError as exc:
        code = exc.response.status_code if exc.response is not None else "?"
        return Balance(
            key, label, True, "unknown", "Could not read balance", detail=f"Provider answered HTTP {code}"
        )
    except Exception as exc:  # noqa: BLE001 - one provider failing must not break the page
        logger.warning("provider balance %s failed: %s", key, type(exc).__name__)
        return Balance(key, label, True, "unknown", "Could not read balance", detail=type(exc).__name__)
    if result is None:
        return Balance(key, label, False, "unconfigured", "No API key configured")
    return result


def balances(*, refresh: bool = False, http: Http = requests.get) -> dict:
    if not refresh:
        cached = cache.get(CACHE_KEY)
        if cached:
            return cached
    with ThreadPoolExecutor(max_workers=len(PROVIDERS)) as pool:
        results = list(pool.map(lambda p: _check(p[0], p[1], p[2], http), PROVIDERS))
    for key, label, setting, dashboard in NO_BALANCE_API:
        configured = bool(getattr(settings, setting, "") or os.environ.get(setting, ""))
        results.append(
            Balance(
                key,
                label,
                configured,
                "unknown" if configured else "unconfigured",
                "No balance API, check the dashboard" if configured else "No API key configured",
                dashboard=dashboard,
            )
        )
    payload = {"checked_at": timezone.now().isoformat(), "providers": [asdict(b) for b in results]}
    cache.set(CACHE_KEY, payload, CACHE_SECONDS)
    return payload
