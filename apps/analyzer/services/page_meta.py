"""What a page says about itself right now: title, search description, main heading, keywords.

Read from the page's own HTML, the way search engines and AI bots first see it, so an action
found by an older analysis can still be worked on.
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from bs4 import BeautifulSoup

from .page_preview import PreviewError, fetch_html

TITLE, DESCRIPTION, HEADING, KEYWORDS = FIELDS = ("title", "description", "heading", "keywords")
# The length that is fine as it is; outside it the field needs a new text.
FINE = {TITLE: (30, 60), DESCRIPTION: (90, 160), HEADING: (10, 70)}
VALUE_MAX = 300
INTRO_MAX = 400
MIN_PARAGRAPH = 40
READERS = 12

MISSING, SHORT, LONG, SHARED, GOOD, UNREAD = "missing", "short", "long", "shared", "good", "unread"


def _text(value: str | None, limit: int = VALUE_MAX) -> str:
    return " ".join((value or "").split())[:limit]


def _meta(soup: BeautifulSoup, name: str) -> str:
    tag = soup.find("meta", attrs={"name": lambda v: bool(v) and v.strip().lower() == name})
    if tag is None:
        return ""
    return _text(tag.get("content"))


def _inner(soup: BeautifulSoup, name: str) -> str:
    """The text of the first such tag, or ''."""
    tag = soup.find(name)
    if tag is None:
        return ""
    return _text(tag.get_text(" "))


def parse(html: str) -> dict:
    """The four fields, plus the first real paragraph so a writer knows what the page is about."""
    soup = BeautifulSoup(html, "html.parser")
    paragraphs = (_text(p.get_text(" "), INTRO_MAX) for p in soup.find_all("p"))
    return {
        TITLE: _inner(soup, "title"),
        DESCRIPTION: _meta(soup, "description"),
        HEADING: _inner(soup, "h1"),
        KEYWORDS: _meta(soup, "keywords"),
        "intro": next((p for p in paragraphs if len(p) >= MIN_PARAGRAPH), ""),
    }


def _read(url: str) -> dict | None:
    try:
        return parse(fetch_html(url))
    except PreviewError:
        return None


def read_all(urls: list[str]) -> dict[str, dict | None]:
    """url -> its fields, or None for a page that couldn't be read."""
    if not urls:
        return {}
    with ThreadPoolExecutor(max_workers=min(READERS, len(urls))) as pool:
        return dict(zip(urls, pool.map(_read, urls), strict=True))


def state_of(field: str, value: str, same: int) -> str:
    """What is wrong with one text; ``same`` is how many of the pages use it."""
    if not value:
        return MISSING
    if field == KEYWORDS:
        return GOOD
    if same > 1:
        return SHARED
    low, high = FINE[field]
    if len(value) < low:
        return SHORT
    return LONG if len(value) > high else GOOD


def states(pages: dict[str, dict | None]) -> dict[str, dict[str, str]]:
    """url -> field -> what is wrong with it, compared with the other pages in the list."""
    used = {f: Counter(p[f].lower() for p in pages.values() if p and p.get(f)) for f in FIELDS}
    return {
        url: {f: state_of(f, page[f], used[f][page[f].lower()]) if page else UNREAD for f in FIELDS}
        for url, page in pages.items()
    }
