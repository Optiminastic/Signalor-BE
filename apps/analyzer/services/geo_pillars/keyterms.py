"""Can an AI crawler see what matters on a page? Most don't run JavaScript, so each page's
important terms are looked for in what the site sends first, before any script runs.

Only the terms a buyer needs are compared, not the whole page: a slider that loads late is
fine, a price that does is not. Pure: no network."""

from __future__ import annotations

import re
from collections.abc import Iterable

from bs4 import BeautifulSoup

PRICE = re.compile(
    r"(?:₹|\$|€|£|\b(?:rs\.?|inr|usd|eur|gbp|aed)\s?)\s?\d[\d,]*(?:\.\d+)?|\b\d[\d,]*(?:\.\d+)?\s?(?:usd|inr|eur|gbp|aed)\b",
    re.I,
)
DESCRIPTION_WORDS = 8
MIN_DESCRIPTION = 12
MAX_PROMPT_WORDS = 8


def visible_text(html: str) -> str:
    """All text a reader sees, menus included; code and data blocks don't count."""
    soup = BeautifulSoup(html or "", "lxml")
    for tag in soup(["script", "style", "template", "noscript"]):
        tag.decompose()
    return " ".join(soup.get_text(" ").split())


def _flat(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def key_terms(brand: str, heading: str, html: str, prompt_words: Iterable[str]) -> dict[str, list[str]]:
    """What must be visible on this page, taken from the page as a browser shows it."""
    text = visible_text(html)
    low = set(re.findall(r"[a-z0-9]+", text.lower()))
    soup = BeautifulSoup(html or "", "lxml")
    paragraphs = [" ".join(p.get_text(" ").split()) for p in soup.find_all("p")]
    longest = max((p for p in paragraphs if len(p.split()) >= MIN_DESCRIPTION), key=len, default="")
    price = PRICE.search(text)
    terms = {
        "brand name": [brand] if _flat(brand) in _flat(text) else [],
        "main heading": [heading] if heading else [],
        "price": [price.group(0)] if price else [],
        "description": [" ".join(longest.split()[:DESCRIPTION_WORDS])] if longest else [],
        "prompt words": [w for w in prompt_words if w in low][:MAX_PROMPT_WORDS],
    }
    return {name: words for name, words in terms.items() if words and _flat(words[0])}


def missing_terms(terms: dict[str, list[str]], raw_html: str) -> list[str]:
    """The kinds of term that only appear once JavaScript has run."""
    raw = f" {_flat(visible_text(raw_html))} "
    out = []
    for name, words in terms.items():
        seen = sum(1 for w in words if f" {_flat(w)} " in raw)
        # One prompt word may differ between two loads; losing half of them is a real gap.
        if seen * 2 < len(words):
            out.append(name)
    return out
