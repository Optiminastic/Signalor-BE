"""Which GA4 traffic sources are AI assistants, and the pages they send visitors to.

A visitor who lands on a page after clicking a link inside an AI answer arrives with
that assistant as the session source. Pages with such visits were cited by the
assistant, which is the evidence the AI readiness view shows next to each page.
"""

from __future__ import annotations

from collections import defaultdict
from urllib.parse import urlparse

# Host (without ``www.``) to the engine label shown to users. A source also matches
# when it is a sub-domain of a listed host.
AI_SOURCE_HOSTS: dict[str, str] = {
    "chatgpt.com": "ChatGPT",
    "chat.openai.com": "ChatGPT",
    "openai.com": "ChatGPT",
    "perplexity.ai": "Perplexity",
    "gemini.google.com": "Gemini",
    "bard.google.com": "Gemini",
    "claude.ai": "Claude",
    "copilot.microsoft.com": "Copilot",
    "you.com": "You.com",
    "poe.com": "Poe",
    "meta.ai": "Meta AI",
    "grok.com": "Grok",
    "deepseek.com": "DeepSeek",
    "chat.deepseek.com": "DeepSeek",
    "phind.com": "Phind",
    "kagi.com": "Kagi",
}
# GA4 reports some assistants by name instead of host.
AI_SOURCE_NAMES: dict[str, str] = {
    "chatgpt": "ChatGPT",
    "perplexity": "Perplexity",
    "gemini": "Gemini",
    "claude": "Claude",
    "copilot": "Copilot",
}
MAX_PAGES = 50


def ai_engine_for_source(source: str) -> str | None:
    """The assistant a GA4 session source belongs to, or None when it is not one."""
    raw = (source or "").strip().lower()
    if not raw:
        return None
    if raw in AI_SOURCE_NAMES:
        return AI_SOURCE_NAMES[raw]
    host = (urlparse(raw if "://" in raw else f"https://{raw}").hostname or raw).removeprefix("www.")
    for known, engine in AI_SOURCE_HOSTS.items():
        if host == known or host.endswith(f".{known}"):
            return engine
    return None


def clean_path(raw: str) -> str:
    """A landing page as a path without the query string ('(not set)' is no page)."""
    value = (raw or "").strip()
    if not value or value == "(not set)":
        return ""
    return urlparse(value).path or "/"


def aggregate_ai_pages(rows: list[tuple[str, str, int]], limit: int = MAX_PAGES) -> list[dict]:
    """Sessions per landing page from AI assistants, busiest page first.

    ``rows`` are ``(session_source, landing_page, sessions)``. Each page lists its
    sessions per assistant, busiest assistant first. Rows from other sources are ignored.
    """
    pages: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for source, landing, sessions in rows:
        engine = ai_engine_for_source(source)
        path = clean_path(landing)
        if engine and path and sessions > 0:
            pages[path][engine] += sessions
    result = [
        {
            "path": path,
            "sessions": sum(engines.values()),
            "engines": [
                {"engine": engine, "sessions": count}
                for engine, count in sorted(engines.items(), key=lambda item: (-item[1], item[0]))
            ],
        }
        for path, engines in pages.items()
    ]
    result.sort(key=lambda page: (-page["sessions"], page["path"]))
    return result[:limit]
