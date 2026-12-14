"""
Detectors, pure: stored or fetched facts in, ``Finding`` list out. No DB, no network.

One finding per kind (never one per page): a kind that covers several pages or
bots lists them in ``items``, so the Calendar shows "Add 3 pages to your sitemap",
not three tasks.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

MAX_ITEMS = 20
MAX_CHECKED = 40
# Paths that are never content pages, so never belong in a sitemap.
SKIP_PREFIXES = (
    "/cdn-cgi/",
    "/wp-admin",
    "/wp-json",
    "/api/",
    "/cart",
    "/checkout",
    "/account",
    # Sign-in and sign-up pages are for people, not search engines.
    "/login",
    "/sign-in",
    "/sign-up",
    "/signin",
    "/signup",
    "/register",
    "/auth",
)
SKIP_SUFFIXES = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".svg",
    ".pdf",
    ".css",
    ".js",
    ".xml",
    ".zip",
    ".ico",
)

SITE_DOWN, HOMEPAGE_NOINDEX, BOTS_BLOCKED = "fix_site_down", "fix_homepage_noindex", "fix_bots_blocked"
SITEMAP_MISSING, NOT_IN_SITEMAP = "fix_sitemap_missing", "fix_pages_not_in_sitemap"
REQUEST_INDEXING, PAGES_DROPPED = "request_indexing", "fix_pages_dropped"
CONNECT_TOOL = "connect_tool"

SITE_KINDS = (SITE_DOWN, HOMEPAGE_NOINDEX, BOTS_BLOCKED, SITEMAP_MISSING)
SITEMAP_KINDS = (NOT_IN_SITEMAP,)
INDEXING_KINDS = (REQUEST_INDEXING, PAGES_DROPPED)
SETUP_KINDS = (CONNECT_TOOL,)


@dataclass(frozen=True)
class Finding:
    kind: str
    title: str
    why: str
    how: str  # what the owner does to fix it
    urgent: bool = False
    items: tuple[str, ...] = field(default_factory=tuple)  # pages or bots it covers
    url: str = ""


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def site_findings(state: dict) -> list[Finding]:
    """From the daily site check's state (homepage, robots.txt, sitemap)."""
    url = state.get("url", "")
    if state.get("down"):
        status = state.get("status") or "no answer"
        return [
            Finding(
                SITE_DOWN,
                "Your site is not loading",
                f"The homepage returned {status}. Search engines and AI crawlers can't read the site while it is down.",
                "Check your hosting or the last deploy and bring the site back up.",
                urgent=True,
                url=url,
            )
        ]
    found = []
    if state.get("noindex"):
        found.append(
            Finding(
                HOMEPAGE_NOINDEX,
                "Remove noindex from your homepage",
                "The homepage tells search engines not to index it, so it can drop out of Google and AI answers.",
                "Remove the noindex robots meta tag (or X-Robots-Tag header) from the homepage.",
                urgent=True,
                url=url,
            )
        )
    bots = tuple(state.get("blocked") or ())
    if bots:
        found.append(
            Finding(
                BOTS_BLOCKED,
                f"Unblock {_count(len(bots), 'crawler')} in robots.txt",
                f"robots.txt tells {', '.join(bots)} not to crawl the site, so those engines can't read or cite it.",
                "Remove the 'Disallow: /' rule for these crawlers from robots.txt.",
                urgent=True,
                items=bots,
                url=urljoin(url, "/robots.txt") if url else "",
            )
        )
    if state.get("sitemap_missing"):
        found.append(
            Finding(
                SITEMAP_MISSING,
                "Add a sitemap to your site",
                "No sitemap was found, so new and changed pages are discovered slowly.",
                "Publish /sitemap.xml (most site builders can generate it) and list it in robots.txt.",
                url=urljoin(url, "/sitemap.xml") if url else "",
            )
        )
    return found


def normalize(url: str) -> str:
    """A page URL without query, fragment or trailing slash, host in lower case."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    host = parsed.netloc.lower().removeprefix("www.")
    return f"https://{host}{parsed.path.rstrip('/')}"


def _is_page(url: str, site_host: str) -> bool:
    parsed = urlparse(url)
    path = parsed.path.lower() or "/"
    same_site = parsed.netloc == site_host
    return same_site and not path.startswith(SKIP_PREFIXES) and not path.endswith(SKIP_SUFFIXES)


def sitemap_findings(
    site_url: str,
    sitemap_urls: list[str],
    known_pages: list[str],
    is_live: Callable[[str], bool] = lambda _url: True,
) -> list[Finding]:
    """Pages we know exist (linked from the homepage, or getting Google traffic) that the
    sitemap doesn't list. Call only when the sitemap was read successfully. ``is_live``
    confirms a candidate really is a page (not a redirect or an error) before it is reported;
    at most ``MAX_CHECKED`` candidates are checked."""
    site_host = urlparse(normalize(site_url)).netloc
    listed = {normalize(u) for u in sitemap_urls}
    known = {normalize(u) for u in known_pages} - {""}
    candidates = sorted(u for u in known - listed if _is_page(u, site_host))
    missing = [u for u in candidates[:MAX_CHECKED] if is_live(u)]
    if not missing:
        return []
    shown = tuple(missing[:MAX_ITEMS])
    return [
        Finding(
            NOT_IN_SITEMAP,
            f"Add {_count(len(missing), 'page')} to your sitemap",
            "These pages exist on your site but your sitemap doesn't list them, so search engines "
            "and AI crawlers find them late or not at all.",
            "Add them to the sitemap (or fix the sitemap generator so new pages are included).",
            items=shown,
            url=shown[0],
        )
    ]


def indexing_findings(report: dict) -> list[Finding]:
    """From the weekly Search Console indexing report (``indexing.report.build``)."""
    found = []
    to_request = tuple(str(i.get("url", "")) for i in report.get("to_request") or [] if i.get("url"))
    if to_request:
        found.append(
            Finding(
                REQUEST_INDEXING,
                f"Request indexing for {_count(len(to_request), 'page')} in Search Console",
                "Google knows these pages but hasn't indexed them. A request usually gets them crawled within days.",
                "Open the Indexing tab in Agent mode; each page has a link straight to Search Console.",
                items=to_request[:MAX_ITEMS],
                url=to_request[0],
            )
        )
    dropped = tuple(str(u) for u in report.get("dropped") or [])
    if dropped:
        found.append(
            Finding(
                PAGES_DROPPED,
                f"{_count(len(dropped), 'page')} dropped out of Google",
                "These pages were indexed last week and are not now. Common causes: noindex, a redirect, or thin content.",
                "Open each page, check it loads and isn't noindex, then request indexing in Search Console.",
                urgent=True,
                items=dropped[:MAX_ITEMS],
                url=dropped[0],
            )
        )
    return found


def setup_findings(waiting: dict[str, int]) -> list[Finding]:
    """``waiting`` maps what tasks are waiting for (e.g. "Connect WordPress...") to how many tasks."""
    if not waiting:
        return []
    need = sorted(waiting, key=lambda k: -waiting[k])
    blocked = sum(waiting.values())
    return [
        Finding(
            CONNECT_TOOL,
            need[0][:300],
            f"{_count(blocked, 'planned task')} can't be drafted until this is connected.",
            "Connect it from Integrations (site tools) or the + next to the chat box (Gmail, Buffer).",
            items=tuple(need[:MAX_ITEMS]),
        )
    ]
