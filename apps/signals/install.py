"""What the GitHub Agent adds to a Next.js site to install Signals tracking (epic
Feature 5): the visit tracker script in the root layout, and a middleware that
reports AI crawler visits. Pure: strings in, strings out.

Nothing secret is written into the customer's repo. The tracker key is public by
design; the server token is read from an environment variable the owner sets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from apps.analyzer.crawler_bots import AI_CRAWLERS

SCRIPT_PATH = "/api/signals/s.js"
SERVER_COLLECT_PATH = "/api/signals/server/collect/"
TOKEN_ENV = "SIGNALOR_SERVER_TOKEN"
# Next.js 16 renamed middleware.ts to proxy.ts (and the export to `proxy`).
PROXY_SINCE_MAJOR = 16
MIDDLEWARE_STEMS = ("middleware", "proxy")
MIDDLEWARE_EXTS = (".ts", ".js")


def script_tag(api_base: str, site_key: str) -> str:
    """The tracker tag as JSX for the root layout."""
    src = f"{api_base.rstrip('/')}{SCRIPT_PATH}"
    return f'<script defer src="{src}" data-site="{site_key}" />'


def inject_tracker_into_layout(layout_src: str, tag: str) -> str | None:
    """Put the tag just before ``</body>``. None when it's already there or there is
    no body to put it in (a layout we don't understand is left alone)."""
    if SCRIPT_PATH in layout_src:
        return None
    idx = layout_src.rfind("</body>")
    if idx < 0:
        return None
    line_start = layout_src.rfind("\n", 0, idx) + 1
    indent = re.match(r"[ \t]*", layout_src[line_start:idx]).group(0)
    return f"{layout_src[:idx]}  {tag}\n{indent}{layout_src[idx:]}"


def next_major(version: str) -> int:
    """ "^16.0.3" -> 16; 0 when unknown."""
    match = re.search(r"\d+", version or "")
    return int(match.group(0)) if match else 0


@dataclass(frozen=True)
class MiddlewareFile:
    path: str
    source: str


def middleware_candidates(src_dir: bool) -> list[str]:
    """Every place an existing middleware (or proxy) could already live."""
    roots = ["src/", ""] if src_dir else ["", "src/"]
    return [f"{root}{stem}{ext}" for root in roots for stem in MIDDLEWARE_STEMS for ext in MIDDLEWARE_EXTS]


_BOT_PATTERN = "|".join(needle for _key, needle, _label in AI_CRAWLERS)


# Written into a TypeScript string, so `\\.` there becomes the regex `\.` (a literal dot).
_MATCHER = r"/((?!_next/static|_next/image|favicon.ico|.*\\.(?:png|jpe?g|gif|svg|webp|avif|ico|css|js|map|woff2?)$).*)"


def crawler_middleware(api_base: str, version: str, src_dir: bool) -> MiddlewareFile:
    """A middleware that reports page requests and AI crawler visits to Signalor from
    the server (fire-and-forget, never delaying the page)."""
    proxy = next_major(version) >= PROXY_SINCE_MAJOR
    name = "proxy" if proxy else "middleware"
    collect = f"{api_base.rstrip('/')}{SERVER_COLLECT_PATH}"
    source = f"""// {name}.ts - reports page requests and AI crawler visits to signalor.ai from the server.
// Set {TOKEN_ENV} in your hosting environment: copy it from Signalor (Signals > Outcomes, tracker card).
import {{ NextResponse, type NextFetchEvent, type NextRequest }} from "next/server"

const AI_BOTS = /{_BOT_PATTERN}/i
const OTHER_BOTS = /bot|crawl|spider|slurp|headless|preview|monitor/i
const TOKEN = process.env.{TOKEN_ENV}
const COLLECT = "{collect}"

function isPrefetch(req: NextRequest): boolean {{
  return (
    req.headers.has("next-router-prefetch") ||
    req.headers.get("purpose") === "prefetch" ||
    (req.headers.get("sec-purpose") ?? "").includes("prefetch")
  )
}}

/** A real page view: a GET for HTML, or a client-side navigation (RSC). */
function isPage(req: NextRequest): boolean {{
  if (req.method !== "GET" || isPrefetch(req)) return false
  return req.headers.has("rsc") || (req.headers.get("accept") ?? "").includes("text/html")
}}

function report(event: NextFetchEvent, payload: Record<string, string>): void {{
  const sent = fetch(COLLECT, {{
    method: "POST",
    headers: {{ authorization: `Bearer ${{TOKEN}}`, "content-type": "application/json" }},
    body: JSON.stringify({{ events: [payload] }}),
  }}).catch(() => undefined)
  event.waitUntil(sent)
}}

export function {name}(req: NextRequest, event: NextFetchEvent) {{
  const ua = req.headers.get("user-agent") ?? ""
  if (TOKEN && AI_BOTS.test(ua)) {{
    report(event, {{ type: "crawler", path: req.nextUrl.pathname, ua }})
  }} else if (TOKEN && !OTHER_BOTS.test(ua) && isPage(req)) {{
    const ip = (req.headers.get("x-forwarded-for") ?? "").split(",")[0].trim() || (req.headers.get("x-real-ip") ?? "")
    report(event, {{ type: "pageview", url: req.nextUrl.href, referrer: req.headers.get("referer") ?? "", ip, ua }})
  }}
  return NextResponse.next()
}}

export const config = {{
  matcher: ["{_MATCHER}"],
}}
"""
    return MiddlewareFile(path=f"{'src/' if src_dir else ''}{name}.ts", source=source)
