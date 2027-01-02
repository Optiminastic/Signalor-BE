"""What a fetched page offers an AI engine: format, freshness, structure, schema, best section.

Pure functions over HTML, so the Cited-Page Inspector's rules can be tested without a network.
"""

from __future__ import annotations

import json
import re
from collections import deque
from datetime import UTC, datetime

from bs4 import BeautifulSoup

# Schema types that no longer earn anything in 2026, so they are not counted as active markup.
RETIRED_SCHEMA = {"SearchAction", "FAQPage"}
MIN_LIST_ITEMS = 3
MAX_SECTIONS = 40
SECTION_CHARS = 1500
SHINGLE = 3
FORUM_HINTS = ("/questions/", "/question/", "/thread", "/forum", "/comments/", "/discussion", "/topic/")
FORMAT_LABELS = {
    "listicle": "Listicle",
    "comparison": "Comparison",
    "guide": "Guide",
    "review": "Review",
    "forum": "Forum thread",
    "product": "Product page",
    "other": "Other",
}
_LISTICLE = re.compile(
    r"\b(top|best)\s+\d+\b|\b\d+\s+(best|top|tools|ways|tips|examples|alternatives)\b", re.I
)
_COMPARISON = re.compile(r"\bvs\.?\b|\bversus\b|\balternatives?\b|\bcompar(e|ison)\b", re.I)
_GUIDE = re.compile(r"\bhow to\b|\bguide\b|\btutorial\b|\bwhat is\b|\bstep[- ]by[- ]step\b", re.I)
_REVIEW = re.compile(r"\breviews?\b|\brated\b|\bpros and cons\b", re.I)
_WORDS = re.compile(r"[a-z0-9']+")
# Words that say nothing about a prompt's topic, so they never count towards relevancy.
_STOP_WORDS = frozenset(
    "a an and are as at be best by can do does for from how i in is it me my of on or our should "
    "that the their this to top us we what when where which who why will with you your".split()
)


def make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "html.parser")


def _json_ld(soup: BeautifulSoup) -> list[dict]:
    """Every JSON-LD object on the page, ``@graph`` flattened, bad blocks skipped."""
    found: list[dict] = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except ValueError:
            continue
        queue = deque(data if isinstance(data, list) else [data])
        while queue:
            item = queue.popleft()
            if not isinstance(item, dict):
                continue
            found.append(item)
            queue.extend(i for i in item.get("@graph", []) if isinstance(i, dict))
    return found


def schema_types(soup: BeautifulSoup) -> list[str]:
    """Distinct schema.org types declared on the page, in the order first seen."""
    types: list[str] = []
    for item in _json_ld(soup):
        raw = item.get("@type", [])
        for name in [raw] if isinstance(raw, str) else raw:
            if isinstance(name, str) and name not in types:
                types.append(name)
    return types


def active_schema(types: list[str]) -> list[str]:
    """The declared types that still count: everything except retired ones."""
    return [t for t in types if t not in RETIRED_SCHEMA]


def _parse_date(raw: str | None) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _meta(soup: BeautifulSoup, prop: str) -> str | None:
    tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
    return tag.get("content") if tag else None


def page_date(soup: BeautifulSoup) -> datetime | None:
    """When the page was last changed (or first published): schema, meta, then a <time> tag."""
    candidates: list[str | None] = []
    for item in _json_ld(soup):
        candidates += [item.get("dateModified"), item.get("datePublished")]
    candidates += [_meta(soup, "article:modified_time"), _meta(soup, "article:published_time")]
    candidates += [tag.get("datetime") for tag in soup.find_all("time", attrs={"datetime": True})[:1]]
    dates = [d for d in (_parse_date(c) for c in candidates) if d]
    return max(dates) if dates else None


def age_days(when: datetime | None, now: datetime) -> int | None:
    return max(0, (now - when).days) if when else None


def visible_words(soup: BeautifulSoup) -> int:
    """Words in the HTML as served, before any JavaScript runs (what a crawler without a browser sees)."""
    copy = make_soup(str(soup))
    for tag in copy(["script", "style", "noscript", "template"]):
        tag.decompose()
    return len(_WORDS.findall(copy.get_text(" ").lower()))


def headings(soup: BeautifulSoup, levels: tuple[str, ...] = ("h2", "h3")) -> list[str]:
    return [h.get_text(" ", strip=True) for h in soup.find_all(list(levels)) if h.get_text(strip=True)]


def classify_format(url: str, title: str, heads: list[str], types: list[str]) -> str:
    """The page's format: listicle, comparison, guide, review, forum, product or other."""
    lowered = url.lower()
    if any(hint in lowered for hint in FORUM_HINTS) or "DiscussionForumPosting" in types:
        return "forum"
    text = f"{title} {' '.join(heads[:12])}"
    for name, pattern in (
        ("comparison", _COMPARISON),
        ("listicle", _LISTICLE),
        ("review", _REVIEW),
        ("guide", _GUIDE),
    ):
        if pattern.search(title) or pattern.search(text):
            return name
    return "product" if "Product" in types or "SoftwareApplication" in types else "other"


def split_sections(soup: BeautifulSoup) -> list[dict]:
    """The page cut at its h2/h3 headings: each section's heading and its text."""
    sections: list[dict] = []
    for head in soup.find_all(["h2", "h3"]):
        parts: list[str] = []
        for sibling in head.find_next_siblings():
            if sibling.name in {"h1", "h2", "h3"}:
                break
            parts.append(sibling.get_text(" ", strip=True))
        text = " ".join(p for p in parts if p)[:SECTION_CHARS]
        if text:
            sections.append({"heading": head.get_text(" ", strip=True), "text": text})
    return sections[:MAX_SECTIONS]


def _text_of(tag) -> str:
    return tag.get_text(" ", strip=True)


def table_chunks(soup: BeautifulSoup) -> list[dict]:
    """Each table as its own chunk, named by its caption or the heading above it."""
    chunks = []
    for table in soup.find_all("table"):
        text = _text_of(table)[:SECTION_CHARS]
        caption = table.find("caption") or table.find_previous(["h1", "h2", "h3", "h4"])
        if text:
            chunks.append({"heading": _text_of(caption) if caption else "", "text": text, "kind": "table"})
    return chunks[:MAX_SECTIONS]


def faq_chunks(soup: BeautifulSoup) -> list[dict]:
    """Each visible question and its answer: ``<details>`` blocks and ``<dl>`` pairs."""
    chunks = []
    for block in soup.find_all("details"):
        question = block.find("summary")
        if question:
            chunks.append({"heading": _text_of(question), "text": _text_of(block)[:SECTION_CHARS]})
    for term in soup.find_all("dt"):
        answer = term.find_next_sibling("dd")
        if answer:
            chunks.append({"heading": _text_of(term), "text": _text_of(answer)[:SECTION_CHARS]})
    return [{**c, "kind": "faq"} for c in chunks if c["text"]][:MAX_SECTIONS]


def page_chunks(soup: BeautifulSoup) -> list[dict]:
    """Everything an answer can lift from: tables and FAQs first, then the headed sections."""
    return [*table_chunks(soup), *faq_chunks(soup), *split_sections(soup)]


def relevancy(chunks: list[dict], prompts: list[str]) -> int | None:
    """Share (0-100) of the prompts' topic words the page covers. None when there are no such words."""
    wanted = {w for p in prompts for w in _WORDS.findall(p.lower())} - _STOP_WORDS
    if not wanted:
        return None
    covered = {w for c in chunks for w in _WORDS.findall(f"{c['heading']} {c['text']}".lower())}
    return round(100 * len(wanted & covered) / len(wanted))


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = _WORDS.findall(text.lower())
    return {tuple(words[i : i + SHINGLE]) for i in range(max(0, len(words) - SHINGLE + 1))}


def best_section(sections: list[dict], answers: list[str]) -> dict | None:
    """The section the AI answers lean on most: the one sharing the most 3-word phrases with them."""
    answer_shingles = set().union(*(_shingles(a) for a in answers)) if answers else set()
    best: dict | None = None
    for section in sections:
        mine = _shingles(f"{section['heading']} {section['text']}")
        shared = len(mine & answer_shingles)
        if shared and (best is None or shared > best["shared"]):
            best = {
                "heading": section["heading"],
                "snippet": section["text"][:300],
                "shared": shared,
                "kind": section.get("kind", "section"),
            }
    return best


def inspect_html(html: str, url: str, now: datetime) -> dict:
    """Every signal read from one page's HTML (no sections: see ``split_sections``)."""
    soup = make_soup(html)
    title = soup.title.get_text(strip=True) if soup.title else ""
    types = schema_types(soup)
    heads = headings(soup)
    date = page_date(soup)
    robots = (_meta(soup, "robots") or "").lower()
    return {
        "title": title,
        "format": classify_format(url, title, heads, types),
        "updated": date.date().isoformat() if date else None,
        "age_days": age_days(date, now),
        "words": visible_words(soup),
        "tables": len(soup.find_all("table")),
        "lists": sum(1 for ul in soup.find_all(["ul", "ol"]) if len(ul.find_all("li")) >= MIN_LIST_ITEMS),
        "questions": sum(1 for h in headings(soup, ("h2", "h3", "h4")) if h.rstrip().endswith("?")),
        "schema": active_schema(types),
        "noindex": "noindex" in robots,
    }
