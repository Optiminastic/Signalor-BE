"""Rules that decide which of the Page Enhancer's rewrites are worth showing.

All deterministic: the writer proposes, these rules keep only rewrites that are
safe and useful. A rewrite is dropped when it
- touches a locked line (prices, buttons, short labels, ratings),
- adds a number the page doesn't already have (prices, counts, dates),
- adds nothing (no phrase, place or link), or
- bloats the line to more than twice its length.
"""

from __future__ import annotations

import re

MIN_EDIT_WORDS = 4
MAX_GROWTH = 2.0
GROWTH_SLACK_CHARS = 40
HEADING_TAGS = ("h1", "h2", "h3", "h4")
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
PRICE_RE = re.compile(r"(?:₹|rs\.?|inr|\$|£|€|usd|gbp|eur)\s*\d", re.IGNORECASE)
RATING_RE = re.compile(r"\d(?:\.\d+)?\s*/\s*5\b|\bstars?\b|\(\d+\s*reviews?\)", re.IGNORECASE)
LABEL_WORDS = frozenset(
    {
        "buy now",
        "add to cart",
        "shop now",
        "view all",
        "learn more",
        "read more",
        "sold out",
        "sale",
        "regular price",
        "sale price",
        "unit price",
    }
)


def is_locked(block: dict) -> bool:
    """A line the enhancer must never rewrite: prices, ratings, buttons, short labels."""
    text = block["text"].strip()
    lowered = text.lower()
    if PRICE_RE.search(text) or RATING_RE.search(text):
        return True
    if any(label in lowered for label in LABEL_WORDS) and len(text.split()) <= MIN_EDIT_WORDS * 2:
        return True
    return block["tag"] not in HEADING_TAGS and len(text.split()) < MIN_EDIT_WORDS


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in NUMBER_RE.findall(text)}


def adds_numbers(current: str, proposed: str, page_text: str) -> bool:
    """True when the rewrite brings in a number that is nowhere on the page."""
    known = _numbers(current) | _numbers(page_text)
    return bool(_numbers(proposed) - known)


def adds_something(segments: list[dict]) -> bool:
    return any(s["kind"] != "text" for s in segments)


def too_long(current: str, proposed: str) -> bool:
    return len(proposed) > MAX_GROWTH * len(current) + GROWTH_SLACK_CHARS


def keep_edit(block: dict, proposed: str, segments: list[dict], page_text: str) -> bool:
    """Whether a rewrite of ``block`` passes every rule."""
    current = block["text"]
    return not (
        is_locked(block)
        or not adds_something(segments)
        or adds_numbers(current, proposed, page_text)
        or too_long(current, proposed)
    )
