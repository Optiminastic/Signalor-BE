"""Cited-Page Inspector: why an AI engine cited a page, and how yours compares.

Fetches the cited page itself (never through crawler logs), reads the signals in
``page_signals`` and matches the page's sections against the stored AI answers that
cited it. Fetches go through the SSRF guard and are cached for a week.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests
from django.core.cache import cache

from ..models import DomainCategory
from ..pipeline.utils import DEFAULT_USER_AGENT
from ..url_guard import SSRFValidationError, guarded_session
from . import page_signals
from .domain_types import known_type
from .page_gaps import compare_signals

logger = logging.getLogger("apps")

CACHE_SECONDS = 7 * 24 * 60 * 60
FETCH_TIMEOUT = 10
MAX_BYTES = 1_500_000
# Bots whose access decides whether an engine can fetch the page when answering.
RETRIEVAL_BOTS = ("OAI-SearchBot", "ChatGPT-User", "PerplexityBot", "Claude-SearchBot", "Googlebot")
FALLBACK_AGENT = "Mozilla/5.0 (compatible; SignalorBot/1.0; +https://signalor.ai)"


def _cache_key(prefix: str, value: str) -> str:
    return f"{prefix}:{hashlib.sha256(value.encode()).hexdigest()}"


def _download(url: str) -> str | None:
    """The page's HTML, or None when it cannot be read. A 403 is retried once as a plain bot."""
    session = guarded_session()
    try:
        for agent in (DEFAULT_USER_AGENT, FALLBACK_AGENT):
            resp = session.get(url, headers={"User-Agent": agent}, timeout=FETCH_TIMEOUT, stream=True)
            try:
                if resp.status_code == 403:
                    continue
                if resp.status_code >= 400 or "html" not in resp.headers.get("content-type", "").lower():
                    return None
                return resp.raw.read(MAX_BYTES, decode_content=True).decode(
                    resp.encoding or "utf-8", "replace"
                )
            finally:
                resp.close()
    except (requests.RequestException, SSRFValidationError):
        logger.info("Cited page fetch failed: %s", url)
    finally:
        session.close()
    return None


def read_page(url: str) -> dict | None:
    """Signals and sections of one page, cached a week. None when it cannot be fetched."""
    key = _cache_key("cited-page-v2", url)  # v2: tables and FAQs are chunks too
    cached = cache.get(key)
    if cached is not None:
        return cached or None
    html = _download(url)
    if html is None:
        cache.set(key, {}, CACHE_SECONDS // 7)
        return None
    soup = page_signals.make_soup(html)
    page = {
        "signals": page_signals.inspect_html(html, url, datetime.now(UTC)),
        "sections": page_signals.page_chunks(soup),
    }
    cache.set(key, page, CACHE_SECONDS)
    return page


def retrieval_access(url: str) -> dict:
    """Which retrieval bots the site's robots.txt lets in; empty lists when it cannot be read."""
    parts = urlsplit(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    key = _cache_key("cited-robots", robots_url)
    cached = cache.get(key)
    if cached is not None:
        return cached
    session = guarded_session()
    result: dict = {"allowed": [], "blocked": []}
    try:
        resp = session.get(robots_url, headers={"User-Agent": FALLBACK_AGENT}, timeout=FETCH_TIMEOUT)
        if resp.status_code < 400:
            parser = RobotFileParser()
            parser.parse(resp.text.splitlines())
            for bot in RETRIEVAL_BOTS:
                result["allowed" if parser.can_fetch(bot, url) else "blocked"].append(bot)
    except (requests.RequestException, SSRFValidationError):
        logger.info("robots.txt fetch failed: %s", robots_url)
    finally:
        session.close()
    cache.set(key, result, CACHE_SECONDS)
    return result


def domain_type(domain: str) -> str:
    """The site's type as a label ("Review Platforms", "Community & Q&A Forums"...)."""
    category = known_type(domain)
    if category is None:
        row = DomainCategory.objects.filter(domain=domain).only("category").first()
        category = row.category if row else None
    return DomainCategory.Category(category).label if category else "Other"


def authority(domain: str) -> float | None:
    """The domain's authority (0-10) from DataForSEO, else Open PageRank. None when neither knows it."""
    from apps.integrations.services.openpagerank import fetch_page_rank

    from .domain_rank import domain_rank

    try:
        rank = domain_rank(domain)
        if rank:
            return round(rank / 100, 1)
        data = fetch_page_rank(domain)
    except Exception:  # noqa: BLE001
        # Optional enrichment: a failure here must never block the inspector.
        return None
    return round(data["page_rank_decimal"], 1) if data.get("found") else None


def inspect_cited_page(url: str, answers: list[str], own_url: str, prompts: list[str] = ()) -> dict:
    """Everything the inspector shows for one cited page, with the brand's own page to compare."""
    domain = urlsplit(url).netloc.lower().removeprefix("www.")
    page = read_page(url)
    result: dict = {
        "url": url,
        "domain": domain,
        "domain_type": domain_type(domain),
        "fetched": page is not None,
        "authority": authority(domain),
        "retrieval": retrieval_access(url),
    }
    if page is None:
        return result
    signals = page["signals"]
    result["signals"] = {**signals, "format_label": page_signals.FORMAT_LABELS[signals["format"]]}
    result["influential_section"] = page_signals.best_section(page["sections"], answers)
    result["relevancy"] = page_signals.relevancy(page["sections"], list(prompts))
    result["own_url"] = own_url
    yours = read_page(own_url) if own_url else None
    result["you"] = yours["signals"] if yours else None
    result["gaps"] = compare_signals(signals, yours["signals"]) if yours else []
    return result
