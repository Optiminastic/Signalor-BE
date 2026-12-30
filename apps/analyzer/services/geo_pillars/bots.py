"""Which AI bots a site lets in: robots.txt's rule for each, and what each gets when it visits.

Each bot's visit is one request for the homepage under that bot's name, spaced out so the
site does not rate-limit the check. A bot that gets the page is let in. It only counts as
blocked when an ordinary browser gets the page and the bot does not; a site may still treat the real bot, coming
from its own network, differently."""

from __future__ import annotations

import logging
import time
from urllib.parse import urlparse

import requests

from ...pipeline.crawler import USER_AGENTS
from ...pipeline.robots_rules import blocked
from ...url_guard import SSRFValidationError, guarded_session

logger = logging.getLogger("apps")

PAUSE_SECONDS = 1.5
TIMEOUT = 10
REFUSED = (401, 403, 406, 451)
CHALLENGE = ("cf-chl", "just a moment", "captcha")
PEEK_BYTES = 20_000

# bot -> (engine, does it visit pages?). Google-Extended is a robots.txt rule, not a visitor.
AI_BOTS: dict[str, tuple[str, bool]] = {
    "GPTBot": ("ChatGPT", True),
    "OAI-SearchBot": ("ChatGPT", True),
    "ChatGPT-User": ("ChatGPT", True),
    "ClaudeBot": ("Claude", True),
    "Claude-SearchBot": ("Claude", True),
    "Claude-User": ("Claude", True),
    "PerplexityBot": ("Perplexity", True),
    "Perplexity-User": ("Perplexity", True),
    "Google-Extended": ("Gemini", False),
    "Googlebot": ("Google Search", True),
    "Bingbot": ("Bing", True),
    "Applebot": ("Apple", True),
    "Meta-ExternalAgent": ("Meta AI", True),
    "Amazonbot": ("Amazon", True),
}


def _get(session: requests.Session, url: str, agent: str) -> tuple[int | None, bool]:
    """(HTTP status, was it a bot-check page?) for one visit; no status when it failed."""
    try:
        with session.get(url, headers={"User-Agent": agent}, timeout=TIMEOUT, stream=True) as resp:
            body = resp.raw.read(PEEK_BYTES, decode_content=True).decode("utf-8", "replace").lower()
            challenge = resp.status_code in (403, 429, 503) and any(mark in body for mark in CHALLENGE)
            return resp.status_code, challenge
    except (requests.RequestException, SSRFValidationError, OSError, ValueError) as exc:
        logger.info("bot check failed for %s: %s", url, exc)
        return None, False


def read_robots(url: str) -> str | None:
    """The site's robots.txt; "" when it has none, so every bot is allowed; None when the site
    refused us or didn't answer, so its rules are unknown."""
    parts = urlparse(url)
    try:
        resp = guarded_session().get(
            f"{parts.scheme}://{parts.netloc}/robots.txt",
            headers={"User-Agent": USER_AGENTS[0]},
            timeout=TIMEOUT,
        )
    except (requests.RequestException, SSRFValidationError, OSError, ValueError) as exc:
        logger.info("robots.txt unreadable for %s: %s", url, exc)
        return None
    if resp.status_code in REFUSED or resp.status_code == 429 or resp.status_code >= 500:
        return None
    if resp.status_code != 200:
        return ""
    if resp.text.lstrip()[:200].lower().startswith(("<!doctype", "<html")):  # a page, not the file
        return None if any(mark in resp.text.lower() for mark in CHALLENGE) else ""
    return resp.text


def access(status: int | None, challenge: bool) -> str:
    if status is None or status == 429 or status >= 500 and not challenge:
        return "unknown"
    if challenge:
        return "challenge"
    if status in REFUSED:
        return "blocked"
    return "ok" if status < 400 else "unknown"


def check(url: str, robots_txt: str | None, *, pause: float = PAUSE_SECONDS) -> list[dict]:
    """Every AI bot's robots.txt rule and live visit, in AI_BOTS order. ``allowed`` is None when
    robots.txt couldn't be read."""
    disallowed = set(blocked(robots_txt or "", AI_BOTS))
    session = guarded_session()
    baseline, challenged = _get(session, url, USER_AGENTS[0])
    browser_in = access(baseline, challenged) == "ok"  # else we can't tell a bot's block from our own
    visiting = baseline is not None and baseline != 429
    rows = []
    for bot, (engine, visits) in AI_BOTS.items():
        status, state = None, "rule_only" if not visits else "unknown"
        if visits and visiting:
            time.sleep(pause)
            status, challenge = _get(session, url, f"Mozilla/5.0 (compatible; {bot}/1.0)")
            seen = access(status, challenge)
            state = seen if browser_in or seen == "ok" else "unknown"
            visiting = status != 429  # asked to slow down: stop instead of pushing on
        rows.append(
            {
                "bot": bot,
                "engine": engine,
                "access": state,
                "status": status,
                "allowed": None if robots_txt is None else bot not in disallowed,
            }
        )
    return rows


def _audit_access(row: dict) -> str:
    if row.get("challenge"):
        return "challenge"
    return "blocked" if row.get("blocked") else access(row.get("status"), False)


def _audit_rule(bot: str, robots: dict) -> bool | None:
    """What the Site Audit read in robots.txt about this bot. None = it doesn't say."""
    if not robots.get("found"):
        return None
    if bot in (robots.get("bots_blocked") or []):
        return False
    known = ("bots_allowed", "bots_partial", "bots_missing")  # missing = no rule, so allowed
    return True if any(bot in (robots.get(k) or []) for k in known) else None


def with_site_audit(rows: list[dict], geo: dict | None) -> list[dict]:
    """The rows with what we couldn't find out ourselves filled in from the same analysis's
    Site Audit, which visits the site its own way and may get in where we are refused."""
    if not geo:
        return rows
    visits = {b.get("bot"): b for b in geo.get("bots") or []}
    robots = geo.get("robots") or {}
    out = []
    for row in rows:
        seen = visits.get(row["bot"])
        if row["access"] == "unknown" and seen:
            row = {**row, "access": _audit_access(seen), "status": seen.get("status")}
        if row["allowed"] is None:
            row = {**row, "allowed": _audit_rule(row["bot"], robots)}
        out.append(row)
    return out
