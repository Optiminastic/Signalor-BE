"""What the crawl read on each page a finding names: the title, the summary or the status.

A finding used to keep only the addresses, so the action page could say that ten pages share a
title but not which title. Kept on the recommendation's evidence, for the kinds where the value
is the problem itself.
"""

from __future__ import annotations

TITLE = "title"
DESCRIPTION = "description"
STATUS = "status"

# Kind of finding (its start) -> what to keep, and the crawl field it comes from.
_KINDS: tuple[tuple[str, str, str], ...] = (
    ("title_", TITLE, "title"),
    ("description_", DESCRIPTION, "meta_description"),
    ("http4xx", STATUS, "status"),
    ("http5xx", STATUS, "status"),
)
VALUE_MAX = 300


def field_for(kind: str) -> str | None:
    """`title`, `description` or `status` when this kind of finding is about one; else None."""
    return next((name for start, name, _ in _KINDS if kind.startswith(start)), None)


def _text(value: object) -> str:
    return " ".join(str(value).split())[:VALUE_MAX] if value is not None else ""


def _about(page: dict) -> str:
    """The page's main heading: what it is about, in the site's own words."""
    h1 = page.get("h1") or []
    return _text(h1[0]) if h1 else ""


def evidence(kind: str, pages: list[str], crawl: dict) -> dict:
    """`{field, values: [{url, value, about}]}`, or {} when the crawl read nothing for it."""
    source = next((src for start, _, src in _KINDS if kind.startswith(start)), None)
    if source is None or crawl.get("status") != "done":
        return {}
    read = {p["url"]: p for p in crawl.get("pages") or [] if p.get("url")}
    values = [
        {"url": url, "value": _text(read[url].get(source)), "about": _about(read[url])}
        for url in pages
        if url in read
    ]
    return {"field": field_for(kind), "values": values} if values else {}
