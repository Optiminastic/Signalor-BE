"""Pages as a browser shows them, for the Page Enhancer's preview and scan.

One headless Chromium (the one Lighthouse uses) serves every request, driven by
Playwright from one event-loop thread. Memory is kept small on purpose:

- each page opens in a fresh, isolated tab that is closed as soon as its HTML is read,
  also on errors and timeouts, so a page's memory is released before the next one;
- images, media, fonts and trackers are never downloaded (the HTML is all we need);
- at most ``MAX_TABS`` pages render at once (one while a site audit runs, since the
  audit's Lighthouse shares the container's memory); the rest wait in line;
- each tab's JavaScript heap is capped, and a page gets ``RENDER_TIMEOUT_SEC``;
- the browser restarts after ``RECYCLE_AFTER`` pages (Chromium slowly leaks), and
  shuts down after ``IDLE_CLOSE_SEC`` without requests, so an idle service holds none.

Bot protection is respected: a challenge or a 401/403/429 is reported as blocked, and
the owner is asked to allow our crawler. We never try to get past it.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import threading
import time
from collections.abc import Callable
from urllib.parse import urlparse

from playwright.async_api import Browser, Playwright, Route, async_playwright
from playwright.async_api import Error as PlaywrightError

CHROME = os.environ.get("CHROME_PATH", "/usr/bin/chromium")
MAX_TABS = max(1, int(os.environ.get("RENDER_MAX_TABS", "2")))
RENDER_TIMEOUT_SEC = 20
SETTLE_MS = 2500  # after the HTML loads, wait at most this long for the page to settle
QUEUE_WAIT_SEC = 60
IDLE_CLOSE_SEC = 60
RECYCLE_AFTER = 50
MAX_HTML_CHARS = 3_000_000
REAPER_EVERY_SEC = 15

BLOCKED_STATUSES = {401, 403, 429}
SKIPPED_TYPES = {"image", "media", "font"}
TRACKERS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "googlesyndication.com",
    "facebook.net",
    "connect.facebook.com",
    "hotjar.com",
    "clarity.ms",
    "segment.io",
    "intercom.io",
    "hs-scripts.com",
    "hs-analytics.net",
    "analytics.tiktok.com",
    "snap.licdn.com",
)
# Pages that are a bot check, not the site: Cloudflare, PerimeterX, DataDome, Akamai.
CHALLENGE_TITLES = ("just a moment", "attention required", "access denied", "verify you are human")
CHALLENGE_MARKERS = ("px-captcha", "captcha-delivery.com", "cf-turnstile", "_cf_chl_opt")
# Cookie banners, chat bubbles and pop-ups float over the page and hide its content in
# a static copy. Floating elements away from the top (the site header stays) and ones
# named like a banner or widget are removed before the HTML is read.
TIDY_JS = """() => {
  const named = /cookie|consent|gdpr|onetrust|cookiebot|chat|intercom|drift|crisp|tawk|zendesk|hubspot-messages|popup|modal|newsletter|rewards/i;
  for (const el of Array.from(document.body.querySelectorAll('*'))) {
    const style = getComputedStyle(el);
    if (style.position !== 'fixed' && style.position !== 'sticky') continue;
    const box = el.getBoundingClientRect();
    const label = (el.id || '') + ' ' + (typeof el.className === 'string' ? el.className : '');
    if (style.position === 'fixed' && (box.top > 80 || named.test(label))) el.remove();
  }
  document.documentElement.style.overflow = 'visible';
  document.body.style.overflow = 'visible';
}"""
LAUNCH_ARGS = [
    "--no-sandbox",  # containers have no user namespaces; Lighthouse runs the same way
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--disable-extensions",
    "--mute-audio",
    "--renderer-process-limit=4",
    "--js-flags=--max-old-space-size=256",
]
CRAWLER = "SignalorBot/1.0 (+https://signalor.ai/bot)"


class RenderBlocked(Exception):
    """The site's bot protection turned the browser away."""


class RenderError(Exception):
    """The page could not be rendered (bad address, timeout, empty page)."""


def _public_host(host: str) -> bool:
    """False for localhost, private, link-local and metadata addresses."""
    host = (host or "").strip("[]").lower()
    if not host or host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True  # a name; the page itself is resolved and checked before it opens


def check_public(url: str) -> None:
    """The page's host must resolve to public addresses only (no SSRF to the network)."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not _public_host(parts.hostname or ""):
        raise RenderError("That address can't be read.")
    try:
        infos = socket.getaddrinfo(parts.hostname, None)
    except OSError as exc:
        raise RenderError("Couldn't reach the page.") from exc
    if not all(ipaddress.ip_address(info[4][0]).is_global for info in infos):
        raise RenderError("That address can't be read.")


def _skip(url: str, resource_type: str) -> bool:
    parts = urlparse(url)
    if parts.scheme in ("data", "blob"):
        return False
    if parts.scheme not in ("http", "https") or not _public_host(parts.hostname or ""):
        return True
    host = (parts.hostname or "").lower()
    return resource_type in SKIPPED_TYPES or any(host == t or host.endswith("." + t) for t in TRACKERS)


def is_challenge(title: str, html: str) -> bool:
    lowered = (title or "").strip().lower()
    return any(lowered.startswith(t) for t in CHALLENGE_TITLES) or any(m in html for m in CHALLENGE_MARKERS)


class Renderer:
    """Thread-safe front for one shared browser; ``render`` blocks the calling thread."""

    def __init__(self, busy: Callable[[], bool] = lambda: False) -> None:
        self._busy = busy
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True, name="renderer").start()
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._user_agent = ""
        self._renders = 0
        self._active = 0
        self._last_used = time.monotonic()
        asyncio.run_coroutine_threadsafe(self._setup(), self._loop).result()

    async def _setup(self) -> None:
        self._tabs = asyncio.Semaphore(MAX_TABS)
        self._solo = asyncio.Lock()  # one page at a time while an audit runs
        self._launching = asyncio.Lock()
        self._loop.create_task(self._reaper())

    def render(self, url: str) -> tuple[str, str]:
        """(html, final url) of the page after its scripts ran."""
        future = asyncio.run_coroutine_threadsafe(self._render(url), self._loop)
        try:
            return future.result(timeout=QUEUE_WAIT_SEC + RENDER_TIMEOUT_SEC + 10)
        except TimeoutError as exc:
            future.cancel()
            raise RenderError("The page reader is busy. Try again in a minute.") from exc

    async def _render(self, url: str) -> tuple[str, str]:
        await self._loop.run_in_executor(None, check_public, url)
        async with self._tabs:
            if self._busy():
                async with self._solo:
                    return await self._open(url)
            return await self._open(url)

    async def _open(self, url: str) -> tuple[str, str]:
        browser = await self._ready()
        self._active += 1
        context = await browser.new_context(
            user_agent=self._user_agent, viewport={"width": 1280, "height": 900}, service_workers="block"
        )
        try:
            page = await context.new_page()
            await page.route("**/*", _filter)
            response = await page.goto(url, wait_until="domcontentloaded", timeout=RENDER_TIMEOUT_SEC * 1000)
            if response is not None and response.status in BLOCKED_STATUSES:
                raise RenderBlocked(url)
            # A redirect must not lead the browser into the private network either.
            await self._loop.run_in_executor(None, check_public, page.url)
            try:
                await page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
            except PlaywrightError:
                pass  # busy pages never go quiet; what has loaded is enough
            if is_challenge(await page.title(), await page.content()):
                raise RenderBlocked(url)
            try:
                await page.evaluate(TIDY_JS)
            except PlaywrightError:
                pass  # a page that refuses the tidy-up is still worth showing
            html = await page.content()
            if is_challenge(await page.title(), html):
                raise RenderBlocked(url)
            if not (await page.inner_text("body")).strip():
                raise RenderError("The page rendered empty.")
            return html[:MAX_HTML_CHARS], page.url
        except PlaywrightError as exc:
            raise RenderError("Couldn't load the page.") from exc
        finally:
            await _close(context)
            self._active -= 1
            self._renders += 1
            self._last_used = time.monotonic()

    async def _ready(self) -> Browser:
        """The shared browser: started on first use, restarted when worn or crashed."""
        async with self._launching:
            worn = self._renders >= RECYCLE_AFTER and self._active == 0
            if self._browser is not None and (worn or not self._browser.is_connected()):
                await self._shutdown()
            if self._browser is None:
                self._pw = await async_playwright().start()
                self._browser = await self._pw.chromium.launch(executable_path=CHROME, args=LAUNCH_ARGS)
                self._user_agent = _user_agent(self._browser.version)
                self._renders = 0
            return self._browser

    async def _shutdown(self) -> None:
        if self._browser is not None:
            await _close(self._browser)
        if self._pw is not None:
            await self._pw.stop()
        self._browser = self._pw = None

    async def _reaper(self) -> None:
        """Close the browser after a quiet minute, so an idle service holds no memory."""
        while True:
            await asyncio.sleep(REAPER_EVERY_SEC)
            idle = time.monotonic() - self._last_used > IDLE_CLOSE_SEC
            if idle and self._active == 0 and self._browser is not None:
                async with self._launching:
                    if self._active == 0:
                        await self._shutdown()


async def _filter(route: Route) -> None:
    request = route.request
    if _skip(request.url, request.resource_type):
        await route.abort()
    else:
        await route.continue_()


async def _close(thing) -> None:
    try:
        await thing.close()
    except PlaywrightError:
        pass  # already gone (crash or timeout); nothing left to free


def _user_agent(version: str) -> str:
    """A normal desktop Chrome string that says, honestly, it's our crawler."""
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{version} Safari/537.36 {CRAWLER}"
    )
