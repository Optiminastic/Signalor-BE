"""Site errors without SiteOne: a SiteOne-shaped report built from pages the analysis
already crawled, plus a polite HEAD check of internal links.

Used only for display (Overview > Site errors, Website > SiteOne) when SiteOne is
not configured. It never feeds GEO scores or recommendations, so turning it on
changes no brand's score. Shape matches the dashboard's ``siteoneReportSchema``."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import requests

from ..url_guard import SSRFValidationError, guarded_session
from .crawler import CrawlResult

logger = logging.getLogger(__name__)

SOURCE = "signalor"
MAX_LINK_CHECKS = 20
LINK_TIMEOUT = 8
LINK_PAUSE = 0.3
SLOW_SECONDS = 1.5
THIN_WORDS = 150
BLOCKED = (401, 403, 429)
AI_BOTS = ("GPTBot", "ClaudeBot", "PerplexityBot")
USER_AGENT = "SignalorAuditBot/1.0 (+https://signalor.ai/bots)"


@dataclass
class LinkCheck:
    url: str
    status: int  # 0 = no answer
    redirected: bool


def _path(url: str) -> str:
    return urlparse(url).path or "/"


def check_links(urls: list[str]) -> list[LinkCheck]:
    """HEAD each internal link (no redirect following), politely; GET when HEAD is refused."""
    session = guarded_session()
    out: list[LinkCheck] = []
    for i, url in enumerate(urls[:MAX_LINK_CHECKS]):
        if i:
            time.sleep(LINK_PAUSE)
        try:
            res = session.head(
                url, allow_redirects=False, timeout=LINK_TIMEOUT, headers={"User-Agent": USER_AGENT}
            )
            if res.status_code in (405, 501):
                res = session.get(
                    url,
                    allow_redirects=False,
                    timeout=LINK_TIMEOUT,
                    headers={"User-Agent": USER_AGENT},
                    stream=True,
                )
                res.close()
            out.append(LinkCheck(url, res.status_code, 300 <= res.status_code < 400))
        except (requests.RequestException, SSRFValidationError):
            out.append(LinkCheck(url, 0, False))
    return out


def _finding(code: str, status: str, text: str) -> dict:
    return {"code": code, "status": status, "text": text}


def _page_findings(page: CrawlResult, is_home: bool) -> list[dict]:
    p, soup = _path(page.url), page.soup
    if page.status_code in BLOCKED:
        return [_finding("blocked", "CRITICAL", f"{p} refuses crawlers (HTTP {page.status_code})")]
    if page.status_code >= 400 or (not page.status_code and page.error):
        return [
            _finding("broken_page", "CRITICAL", f"{p} does not load (HTTP {page.status_code or 'no answer'})")
        ]
    if soup is None:
        return []
    found: list[dict] = []
    robots = soup.find("meta", attrs={"name": "robots"})
    if robots and "noindex" in (robots.get("content") or "").lower():
        found.append(_finding("noindex", "CRITICAL" if is_home else "WARNING", f"{p} is set to noindex"))
    title = soup.find("title")
    if not (title and title.get_text(strip=True)):
        found.append(_finding("no_title", "WARNING", f"{p} has no title"))
    if not soup.find("meta", attrs={"name": "description"}):
        found.append(_finding("no_meta_description", "WARNING", f"{p} has no meta description"))
    h1s = soup.find_all("h1")
    if len(h1s) != 1:
        found.append(_finding("h1_count", "WARNING", f"{p} has {len(h1s)} H1 headings (expected 1)"))
    if page.load_time > SLOW_SECONDS:
        found.append(_finding("slow", "WARNING", f"{p} took {page.load_time:.1f}s to load"))
    if len((page.text or "").split()) < THIN_WORDS:
        found.append(_finding("thin_content", "NOTICE", f"{p} has very little text"))
    if not soup.find("link", rel=lambda v: v and "canonical" in v):
        found.append(_finding("no_canonical", "NOTICE", f"{p} has no canonical URL"))
    if not soup.find("meta", property="og:image"):
        found.append(_finding("no_og_image", "NOTICE", f"{p} has no social share image"))
    return found


def _security_findings(home: CrawlResult) -> list[dict]:
    if not home.is_https:
        return [_finding("no_https", "WARNING", "The site is not served over HTTPS")]
    html = home.html or ""
    if 'src="http://' in html or "src='http://" in html:
        return [_finding("mixed_content", "WARNING", "The home page loads insecure (http) resources")]
    return []


def _link_findings(checks: list[LinkCheck]) -> list[dict]:
    found = []
    for c in checks:
        if c.status in BLOCKED:
            found.append(
                _finding("link_blocked", "WARNING", f"{_path(c.url)} refuses crawlers (HTTP {c.status})")
            )
        elif c.status >= 400 or c.status == 0:
            found.append(
                _finding(
                    "broken_link",
                    "CRITICAL",
                    f"Broken internal link: {_path(c.url)} (HTTP {c.status or 'no answer'})",
                )
            )
        elif c.redirected:
            found.append(_finding("redirect", "NOTICE", f"Internal link redirects: {_path(c.url)}"))
    return found


def build_report(
    home: CrawlResult, pages: list[CrawlResult], checks: list[LinkCheck], robots_allowed: dict[str, bool]
) -> dict:
    """The SiteOne-shaped report. Pure: crawled pages and link checks in, report out."""
    findings = _page_findings(home, True) + [f for pg in pages for f in _page_findings(pg, False)]
    blocked_bots = [b for b in AI_BOTS if not robots_allowed.get(b, True)]
    if blocked_bots:
        findings.append(
            _finding("ai_bots_blocked", "CRITICAL", f"robots.txt blocks {', '.join(blocked_bots)}")
        )
    security = _security_findings(home)
    findings += security + _link_findings(checks)
    times = sorted(int(pg.load_time * 1000) for pg in [home, *pages] if pg.load_time)
    severity = {s: sum(1 for f in findings if f["status"] == s) for s in ("CRITICAL", "WARNING", "NOTICE")}
    return {
        "source": SOURCE,
        "overall_score": None,  # not scored: this report is for display only
        "findings": findings,
        "severity_counts": severity,
        "counts": {
            "broken_links": sum(1 for c in checks if c.status >= 400 or c.status == 0)
            - sum(1 for c in checks if c.status in BLOCKED),
            "redirects": sum(1 for c in checks if c.redirected),
            "security_findings": len(security),
            "pages_crawled": 1 + len(pages),
        },
        "stats": {"total_urls": 1 + len(pages) + len(checks)},
        "performance": {
            "request_ms_avg": round(sum(times) / len(times)) if times else 0,
            "request_ms_max": times[-1] if times else 0,
            "request_ms_p90": times[int(0.9 * (len(times) - 1))] if times else 0,
        },
    }


def site_report(home: CrawlResult, pages: list[CrawlResult]) -> dict | None:
    """Report for the analysis: link checks over the home page's unvisited internal links.
    Best effort: any failure returns None and the card stays empty, never blocks the run."""
    from .sitemap_audit import fetch_robots

    try:
        visited = {pg.url.rstrip("/") for pg in [home, *pages]}
        to_check = [u for u in dict.fromkeys(home.internal_links or []) if u.rstrip("/") not in visited]
        robots = fetch_robots(home.url).get("allowed", {})
        return build_report(home, list(pages), check_links(to_check), robots)
    except Exception:  # noqa: BLE001 - display-only enrichment must never break the analysis
        logger.exception("site report failed for %s", home.url)
        return None
