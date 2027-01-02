"""Fast, script-free copies of a brand's live pages for the Page Enhancer preview.

The preview has to look like the real page, also on sites built in the browser, so
the page is rendered once in the Site Audit service's headless Chromium (plain fetch
only in local development, where that service isn't set up), strip everything that runs code (scripts, inline handlers, iframes,
meta refresh) and keep the markup and stylesheets. The frontend shows it in a
sandboxed frame where scripts can't run anyway; stripping them makes the copy
smaller and stops the browser downloading them.

Only pages on the brand's own site are fetched, through the SSRF-guarded session.
"""

from __future__ import annotations

import logging
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from django.core.cache import cache

from ..pipeline.sitemap_audit import discover_sitemap
from ..site_audit.client import SiteAuditBlocked, SiteAuditClient, SiteAuditError, renderer_configured
from ..url_guard import SSRFValidationError, guarded_session

logger = logging.getLogger(__name__)

PREVIEW_TTL = 60 * 60  # an hour: the preview is a look, not the source of truth
SITEMAP_TTL = 6 * 60 * 60
MAX_HTML_BYTES = 3_000_000
FETCH_TIMEOUT = 12
USER_AGENT = "Mozilla/5.0 (compatible; SignalorBot/1.0; +https://signalor.ai)"
# Sites behind bot protection (Cloudflare, PerimeterX, Akamai) refuse automated visits
# with these. We say so plainly; we never try to get past the protection.
BLOCKED_STATUSES = {401, 403, 429}
BLOCKED_MESSAGE = (
    "This site's bot protection blocked our page reader. To fix it, allow SignalorBot "
    '(its user agent contains "SignalorBot") in your Cloudflare or firewall bot settings, then '
    "try again. Until then, use Excel wireframe to work on this page's copy."
)

# Without JavaScript, scroll-reveal and fade-in libraries leave content invisible.
# These rules undo the common ones so the copy looks like the page after load.
_NO_JS_CSS = """
html, body { opacity: 1 !important; visibility: visible !important; }
[data-aos], .aos-init, .wow, .reveal, .fade-in, .animate__animated,
[class*="scroll-trigger"], [class*="animate--"] {
  opacity: 1 !important; transform: none !important; visibility: visible !important;
  animation: none !important;
}
"""

_STRIP_TAGS = ("script", "iframe", "object", "embed", "frame", "frameset", "base")
_LAZY_ATTRS = (("data-src", "src"), ("data-srcset", "srcset"), ("data-lazy-src", "src"))


class PreviewError(Exception):
    """The page could not be fetched or isn't on the brand's site."""


def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def same_site(site_url: str, url: str) -> bool:
    """True when url is on the brand's own domain (www. or not), over http(s)."""
    if urlparse(url).scheme not in ("http", "https"):
        return False
    return bool(_host(site_url)) and _host(site_url) == _host(url)


def fetch_html(url: str) -> str:
    session = guarded_session()
    try:
        resp = session.get(url, timeout=FETCH_TIMEOUT, headers={"User-Agent": USER_AGENT}, stream=True)
        if resp.status_code in BLOCKED_STATUSES:
            raise PreviewError(BLOCKED_MESSAGE)
        if not resp.ok:
            raise PreviewError(f"The page answered {resp.status_code}.")
        if "html" not in resp.headers.get("Content-Type", "text/html").lower():
            raise PreviewError("That address isn't a web page.")
        body = resp.raw.read(MAX_HTML_BYTES + 1, decode_content=True)
        resp.close()
    except SSRFValidationError as exc:
        raise PreviewError("That address can't be previewed.") from exc
    except PreviewError:
        raise
    except Exception as exc:  # network errors, timeouts, bad TLS
        logger.info("page preview fetch failed for %s: %s", url, exc)
        raise PreviewError("Couldn't reach the page.") from exc
    if len(body) > MAX_HTML_BYTES:
        raise PreviewError("The page is too large to preview.")
    encoding = resp.encoding or "utf-8"
    return body.decode(encoding, errors="replace")


def read_page(url: str) -> str:
    """The page as a browser shows it (headless Chromium), or a plain fetch in local dev."""
    if not renderer_configured():
        return fetch_html(url)
    try:
        return SiteAuditClient.from_settings().render(url)
    except SiteAuditBlocked as exc:
        raise PreviewError(BLOCKED_MESSAGE) from exc
    except SiteAuditError as exc:
        logger.info("page render failed for %s: %s", url, exc)
        raise PreviewError(str(exc) or "Couldn't load the page.") from exc


def _drop_code(soup: BeautifulSoup) -> None:
    for tag in soup.find_all(_STRIP_TAGS):
        tag.decompose()
    for meta in soup.find_all("meta"):
        if (meta.get("http-equiv") or "").lower() == "refresh":
            meta.decompose()
    for link in soup.find_all("link"):
        rel = " ".join(link.get("rel") or []).lower()
        if "modulepreload" in rel or (link.get("as") or "").lower() == "script":
            link.decompose()
    for tag in soup.find_all(True):
        for attr in list(tag.attrs):
            value = tag.attrs[attr]
            text = value if isinstance(value, str) else " ".join(value)
            if attr.lower().startswith("on") or text.strip().lower().startswith("javascript:"):
                del tag.attrs[attr]


def _show_lazy_images(soup: BeautifulSoup) -> None:
    for img in soup.find_all(["img", "source"]):
        for lazy, real in _LAZY_ATTRS:
            if img.get(lazy) and (not img.get(real) or str(img.get(real)).startswith("data:")):
                img[real] = img[lazy]
        if img.name == "img":
            img["loading"] = "lazy"


def clean_html(html: str, url: str) -> str:
    """The page's markup and styles with every way to run code removed."""
    soup = BeautifulSoup(html, "lxml")
    _drop_code(soup)
    _show_lazy_images(soup)
    head = soup.head or soup.new_tag("head")
    if soup.head is None and soup.html is not None:
        soup.html.insert(0, head)
    base = soup.new_tag("base", href=url)
    head.insert(0, base)
    style = soup.new_tag("style")
    style.string = _NO_JS_CSS
    head.append(style)
    return str(soup)


def preview_html(url: str) -> str:
    """A cached, script-free copy of the page at url."""
    key = f"page-preview:v2:{url}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    html = clean_html(read_page(url), url)
    cache.set(key, html, PREVIEW_TTL)
    return html


def sitemap_urls(site_url: str) -> list[str]:
    """The site's sitemap URLs (cached), only those on the brand's own domain."""
    key = f"page-preview:sitemap:v2:{_host(site_url)}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        found = discover_sitemap(site_url).get("urls") or []
    except Exception as exc:
        logger.info("sitemap discovery failed for %s: %s", site_url, exc)
        found = []
    urls = [u for u in found if same_site(site_url, u)]
    cache.set(key, urls, SITEMAP_TTL)
    return urls


def absolute(site_url: str, path_or_url: str) -> str:
    return urljoin(site_url, path_or_url)
