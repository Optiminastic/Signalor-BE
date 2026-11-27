"""Where a visit came from, decided once from its first page. Pure: no Django.

Order matters, most certain first:
1. a valid signed placement tag (``sg``) - exact, it names the action;
2. a referrer on a site where exactly one live backlink action placed a link;
3. an AI engine (by referrer, or by the ``utm_source`` engines add to their links);
4. a search engine;
5. any other site;
6. nothing - direct.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

from apps.signals.tagging import PLACEMENT_PARAM, resolve_placement

# Host (or host suffix) -> engine name. Matched against the referrer and utm_source.
AI_ENGINES: dict[str, str] = {
    "chatgpt.com": "ChatGPT",
    "chat.openai.com": "ChatGPT",
    "perplexity.ai": "Perplexity",
    "gemini.google.com": "Gemini",
    "bard.google.com": "Gemini",
    "claude.ai": "Claude",
    "copilot.microsoft.com": "Copilot",
    "chat.deepseek.com": "DeepSeek",
    "grok.com": "Grok",
    "meta.ai": "Meta AI",
    "you.com": "You.com",
}

SEARCH_HOSTS = (
    "google.",
    "bing.com",
    "duckduckgo.com",
    "search.yahoo.",
    "ecosia.org",
    "yandex.",
    "baidu.com",
    "search.brave.com",
)


@dataclass(frozen=True)
class Attribution:
    source: str  # TrackedVisit.Source value
    detail: str = ""  # referring host or engine name
    action_id: str = ""
    tagged: bool = False


def _host(url: str) -> str:
    return urlparse(url or "").netloc.lower().split(":")[0].removeprefix("www.")


def _matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def ai_engine(host: str) -> str:
    """The engine a host belongs to, or ""."""
    return next((name for domain, name in AI_ENGINES.items() if host and _matches(host, domain)), "")


def is_search(host: str) -> bool:
    return any(host.startswith(s) or f".{s}" in f".{host}" for s in SEARCH_HOSTS)


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(url or "").query)


def attribute(page_url: str, referrer: str, site_host: str, backlink_hosts: dict[str, str]) -> Attribution:
    """Credit a visit from its landing page and referrer.

    ``backlink_hosts`` maps a host to the one live backlink action on it; hosts with
    several actions are left out by the caller, since the referrer can't say which.
    """
    query = _query(page_url)
    action = resolve_placement((query.get(PLACEMENT_PARAM) or [""])[0])
    ref_host = _host(referrer)
    if action:
        return Attribution("placement", ref_host or (query.get("utm_source") or [""])[0], action, tagged=True)
    if ref_host and ref_host != site_host and ref_host in backlink_hosts:
        return Attribution("backlink", ref_host, backlink_hosts[ref_host])
    engine = ai_engine(ref_host) or ai_engine((query.get("utm_source") or [""])[0].lower())
    if engine:
        return Attribution("ai", engine)
    if not ref_host or _matches(ref_host, site_host):
        return Attribution("direct")
    if is_search(ref_host):
        return Attribution("search", ref_host)
    return Attribution("referral", ref_host)
