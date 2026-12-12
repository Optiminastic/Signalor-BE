"""Rules that decide which of the Page Enhancer's rewrites are worth showing.

All deterministic: the writer proposes, these rules keep only rewrites that are
safe and useful. A rewrite is dropped when it
- touches a locked line (prices, buttons, short labels, ratings) or a section of
  customers' own words (reviews, testimonials),
- adds a number the page doesn't already have (prices, counts, dates),
- adds nothing new (no link, and no phrase or place with a word the line lacks), or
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
RATING_RE = re.compile(
    r"\d(?:\.\d+)?\s*/\s*5\b|\bstars?\b|\d[\d,]*\)?\s+(?:total\s+)?(?:reviews?|ratings?)\b",
    re.IGNORECASE,
)
MAX_PHRASE_USES = 2  # per page; more reads as keyword stuffing
QUOTE_SECTION_RE = re.compile(
    r"\b(reviews?|testimonials?|customers? (say|love)|what (people|our customers|clients) say|loved by)\b",
    re.IGNORECASE,
)
WORD_RE = re.compile(r"[a-z0-9]+")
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


def is_quote_section(heading: str) -> bool:
    """Reviews and testimonials are customers' own words: never rewritten."""
    return bool(QUOTE_SECTION_RE.search(heading or ""))


def _words(text: str) -> set[str]:
    return set(WORD_RE.findall(text.lower()))


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in NUMBER_RE.findall(text)}


def adds_numbers(current: str, proposed: str, page_text: str) -> bool:
    """True when the rewrite brings in a number that is nowhere on the page."""
    known = _numbers(current) | _numbers(page_text)
    return bool(_numbers(proposed) - known)


def adds_something(segments: list[dict], current: str) -> bool:
    """A link, or a marked phrase or place with at least one word the line lacks."""
    known = _words(current)
    return any(s["kind"] == "link" or (s["kind"] != "text" and _words(s["text"]) - known) for s in segments)


def overused(segments: list[dict], uses: dict[str, int]) -> bool:
    """True when every phrase this rewrite adds is already used MAX_PHRASE_USES times on the
    page. Records the uses of a rewrite that is kept (call only for rewrites that pass)."""
    phrases = [" ".join(s["text"].lower().split()) for s in segments if s["kind"] in ("primary", "local")]
    has_link = any(s["kind"] == "link" for s in segments)
    if phrases and not has_link and all(uses.get(p, 0) >= MAX_PHRASE_USES for p in phrases):
        return True
    for phrase in phrases:
        uses[phrase] = uses.get(phrase, 0) + 1
    return False


def too_long(current: str, proposed: str) -> bool:
    return len(proposed) > MAX_GROWTH * len(current) + GROWTH_SLACK_CHARS


def keep_edit(block: dict, proposed: str, segments: list[dict], page_text: str) -> bool:
    """Whether a rewrite of ``block`` passes every rule."""
    current = block["text"]
    return not (
        is_locked(block)
        or not adds_something(segments, current)
        or adds_numbers(current, proposed, page_text)
        or too_long(current, proposed)
    )
