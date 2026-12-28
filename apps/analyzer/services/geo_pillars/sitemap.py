"""The site's own list of its pages, with the date each last changed."""

from __future__ import annotations

import logging
from datetime import date
from urllib.parse import urlparse

import requests

from core import xml_safe

from ...pipeline.crawler import USER_AGENTS
from ...pipeline.robots_rules import sitemaps
from ...url_guard import SSRFValidationError, guarded_session
from .dates import parse_date

logger = logging.getLogger("apps")

MAX_FILES = 6
MAX_URLS = 3000
MAX_BYTES = 5_000_000
TIMEOUT = 10


def _tag(element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _entries(session: requests.Session, url: str) -> tuple[list[str], dict[str, date | None]]:
    """(further sitemap files, pages with their dates) in one sitemap file."""
    with session.get(url, headers={"User-Agent": USER_AGENTS[0]}, timeout=TIMEOUT, stream=True) as resp:
        if resp.status_code != 200:
            return [], {}
        body = resp.raw.read(MAX_BYTES + 1, decode_content=True)
    if len(body) > MAX_BYTES:
        return [], {}
    files: list[str] = []
    pages: dict[str, date | None] = {}
    for node in xml_safe.fromstring(body):
        fields = {_tag(child): (child.text or "").strip() for child in node}
        if not fields.get("loc"):
            continue
        if _tag(node) == "sitemap":
            files.append(fields["loc"])
        else:
            pages[fields["loc"]] = parse_date(fields.get("lastmod"))
    return files, pages


def read_sitemap(url: str, robots_txt: str) -> dict[str, date | None]:
    """Page address -> last change (None when not given). Empty when there is no sitemap."""
    parts = urlparse(url)
    queue = sitemaps(robots_txt) or [f"{parts.scheme}://{parts.netloc}/sitemap.xml"]
    session, pages, read = guarded_session(), {}, 0
    while queue and read < MAX_FILES and len(pages) < MAX_URLS:
        file = queue.pop(0)
        read += 1
        try:
            more, found = _entries(session, file)
        except (requests.RequestException, SSRFValidationError, ValueError, SyntaxError, OSError) as exc:
            logger.info("geo pillars: sitemap unreadable %s: %s", file, exc)
            continue
        queue += more
        pages.update(found)
    return dict(list(pages.items())[:MAX_URLS])
