"""What the GitHub Agent adds to a Next.js site to install Signals tracking (epic
Feature 5): the visit tracker script in the root layout, and a middleware that
reports AI crawler visits. Pure: strings in, strings out.

Nothing secret is written into the customer's repo. The tracker key is public by
design; the crawler token is read from an environment variable the owner sets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from apps.analyzer.crawler_bots import AI_CRAWLERS

SCRIPT_PATH = "/api/signals/s.js"
CRAWLER_INGEST_PATH = "/api/analyzer/crawler/ingest/"
TOKEN_ENV = "SIGNALOR_CRAWLER_TOKEN"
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


def crawler_middleware(api_base: str, version: str, src_dir: bool) -> MiddlewareFile:
    """A middleware that reports AI crawler requests to Signalor, fire-and-forget."""
    proxy = next_major(version) >= PROXY_SINCE_MAJOR
    name = "proxy" if proxy else "middleware"
    ingest = f"{api_base.rstrip('/')}{CRAWLER_INGEST_PATH}"
    source = f"""// {name}.ts - reports AI crawler visits to signalor.ai (fire-and-forget).
// Set {TOKEN_ENV} in your hosting environment: copy it from Signalor (Signals > Website > Crawlers).
import {{ NextResponse, type NextRequest }} from "next/server"

const AI_BOTS = /{_BOT_PATTERN}/i
const TOKEN = process.env.{TOKEN_ENV}

export function {name}(req: NextRequest) {{
  const ua = req.headers.get("user-agent") ?? ""
  if (TOKEN && AI_BOTS.test(ua)) {{
    void fetch("{ingest}", {{
      method: "POST",
      headers: {{ "content-type": "application/json" }},
      body: JSON.stringify({{ token: TOKEN, hits: [{{ path: req.nextUrl.pathname, user_agent: ua }}] }}),
    }}).catch(() => {{}})
  }}
  return NextResponse.next()
}}

export const config = {{
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
}}
"""
    return MiddlewareFile(path=f"{'src/' if src_dir else ''}{name}.ts", source=source)
