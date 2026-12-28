"""What a website is built with, read from its homepage. Shown in onboarding, used nowhere else.

Every platform leaves marks in the page or its headers. One mark is not proof (Framer's own
site loads a file from Shopify), so a name is given only when at least two match. When we
can't tell, or the site refuses us, no platform is named.
"""

from __future__ import annotations

import logging
import re
from typing import TypedDict
from urllib.parse import urlparse

from django.core.cache import cache

from ..url_guard import SSRFValidationError, guarded_session
from .page_preview import USER_AGENT

logger = logging.getLogger(__name__)

CACHE_SECONDS = 24 * 60 * 60
FAILED_CACHE_SECONDS = 10 * 60
FETCH_TIMEOUT = 8
MAX_BYTES = 1_500_000
MARKS_NEEDED = 2
# Answers of a site that is there but keeps us out.
REFUSED = (401, 403, 405, 406, 429, 451, 503)


class SiteStack(TypedDict):
    stack: str
    found: bool


NOTHING: SiteStack = {"stack": "", "found": False}

# name -> marks in "headers + page". Header lines read "name: value". Earlier wins a tie.
STACKS: dict[str, tuple[str, ...]] = {
    "Shopify": (
        r"cdn\.shopify\.com|/cdn/shop/",
        r"Shopify\.(theme|shop)\b",
        r"^(x-shopid|x-shopify[\w-]*|powered-by: shopify)",
    ),
    "WordPress": (r"/wp-content/", r"/wp-includes/|/wp-json", r"name=.generator.[^>]*WordPress"),
    "Webflow": (r"data-wf-(site|page)", r"website-files\.com", r"name=.generator.[^>]*Webflow"),
    "Framer": (r"framerusercontent\.com", r"data-framer-", r"name=.generator.[^>]*Framer"),
    "Wix": (r"wixstatic\.com|parastorage\.com", r"^x-wix-", r"name=.generator.[^>]*Wix"),
    "Squarespace": (
        r"static1?\.squarespace\.com",
        r"Static\.SQUARESPACE",
        r"^server: squarespace",
    ),
    "Next.js": (r"/_next/static", r"__NEXT_DATA__|self\.__next_f", r"^x-powered-by: next"),
}
_MARKS = {
    name: [re.compile(mark, re.IGNORECASE | re.MULTILINE) for mark in marks] for name, marks in STACKS.items()
}


def name_stack(page: str) -> str:
    """The platform with the most marks in the page, or "" below MARKS_NEEDED."""
    found = {name: sum(bool(m.search(page)) for m in marks) for name, marks in _MARKS.items()}
    best = max(found, key=lambda name: found[name])
    return best if found[best] >= MARKS_NEEDED else ""


def _read(url: str) -> tuple[bool, str]:
    """(is there a site?, its headers and homepage as one text). A site that refuses us is
    still there; its text is then empty."""
    try:
        resp = guarded_session().get(
            url, timeout=FETCH_TIMEOUT, headers={"User-Agent": USER_AGENT}, stream=True
        )
        with resp:
            if not resp.ok:
                return resp.status_code in REFUSED, ""
            body = resp.raw.read(MAX_BYTES, decode_content=True)
    except SSRFValidationError:
        return False, ""
    except Exception as exc:  # network errors, timeouts, bad TLS
        logger.info("site stack fetch failed for %s: %s", url, exc)
        return False, ""
    headers = "\n".join(f"{key}: {value}" for key, value in resp.headers.items())
    return True, f"{headers}\n{body.decode('utf-8', errors='replace')}"


def site_stack(raw_url: str) -> SiteStack:
    """Whether ``raw_url`` leads to a website and what it is built with. Remembered for a day
    per host."""
    url = raw_url if "://" in raw_url else f"https://{raw_url}"
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return NOTHING
    if "." not in host:
        return NOTHING
    key = f"site-stack:v2:{host}"
    known = cache.get(key)
    if known is not None:
        return known
    found, page = _read(f"{urlparse(url).scheme}://{host}/")
    result: SiteStack = {"stack": name_stack(page) if page else "", "found": found}
    cache.set(key, result, CACHE_SECONDS if page else FAILED_CACHE_SECONDS)
    return result
