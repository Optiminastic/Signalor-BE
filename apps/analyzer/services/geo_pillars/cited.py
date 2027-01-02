"""Which of the pages AI engines cite for the brand's prompts name the brand, and which don't.

The pages come from the answers the Overview counts (the latest per prompt and engine). Each is
opened once with a plain visit, never a paid lookup. A page we can't read, or that shows almost
no text without JavaScript, is "unknown": it is never reported as leaving the brand out."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from bs4 import BeautifulSoup

from ...models import AnalysisRun, PromptCitation
from ...pipeline.ai_visibility import _match_brand
from .. import page_preview
from ..cited_urls import display_url, page_key
from ..prompt_kpis import DEFAULT_DAYS, _competitors, latest_answer_ids, window_for_days
from .offsite import Brand, squash
from .pages import host

MAX_READ = 150  # the most cited first; the rest are counted, not opened
READERS = 6
MIN_WORDS = 80  # less than this is a shell, a challenge page or a login wall
MAX_PROMPTS = 3
QUOTE_CHARS = 90  # kept on each side of a brand name
YOU = ""  # the brand's own key among the quotes, so no competitor name can clash with it
MENTIONS, MISSING, UNKNOWN = "mentions", "missing", "unknown"
CODE = re.compile(r"<(script|style|noscript|svg)\b.*?</\1\s*>", re.S | re.I)


def cited_pages(run: AnalysisRun) -> list[dict]:
    """Pages on other sites, the ones used in most answers first. Tracked competitors' own sites
    are left out: they would never name the brand."""
    ids = latest_answer_ids(run, window_for_days(DEFAULT_DAYS))
    rows = (
        PromptCitation.objects.filter(prompt_result_id__in=ids, is_brand=False, is_competitor=False)
        .exclude(domain="")
        .order_by("id")
        .values_list(
            "url",
            "title",
            "prompt_result_id",
            "prompt_result__engine",
            "prompt_result__prompt_track__prompt_text",
        )
    )
    pages: dict[str, dict] = {}
    for url, title, answer, engine, prompt in rows:
        if not re.match(r"https?://", url or ""):
            continue
        blank = {"url": display_url(url), "title": "", "answers": set(), "engines": set(), "prompts": {}}
        page = pages.setdefault(page_key(url), blank)
        page["title"] = page["title"] or (title or "").strip()
        page["answers"].add(answer)
        page["engines"].add(engine)
        page["prompts"][prompt] = True
    ranked = sorted(pages.values(), key=lambda p: (-len(p["answers"]), -len(p["engines"]), p["url"]))
    return [
        {
            "url": p["url"],
            "site": host(p["url"]),
            "title": p["title"][:200],
            "answers": len(p["answers"]),
            "engines": sorted(p["engines"]),
            "prompts": list(p["prompts"])[:MAX_PROMPTS],
        }
        for p in ranked
    ]


def _text(html: str) -> tuple[str, str]:
    """(title, the words a visitor reads)."""
    soup = BeautifulSoup(CODE.sub(" ", html), "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    return title, " ".join(soup.get_text(" ").split())


def verdict(html: str, brand: Brand, plain_name: str = "") -> str:
    """Does this page name the brand or link to its site?"""
    title, text = _text(html)
    if (brand.domain and brand.domain in html.lower()) or brand.names(f"{title} {text}"):
        return MENTIONS
    # Too little to judge, or a name like the brand's that may be another company's.
    if len(text.split()) < MIN_WORDS or (plain_name and squash(plain_name) in squash(text)):
        return UNKNOWN
    return MISSING


def quote(text: str, aliases: list[str]) -> str:
    """The words around the first place ``text`` names the brand; empty when it is only linked."""
    hits = [re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", text, re.I) for a in aliases]
    spans = [hit.span() for hit in hits if hit]
    if not spans:
        return ""
    start, end = min(spans)
    before = text[max(0, start - QUOTE_CHARS) : start]
    after = text[end : end + QUOTE_CHARS]
    if start > QUOTE_CHARS:  # don't open or close on half a word
        before = before.partition(" ")[2]
    if end + QUOTE_CHARS < len(text):
        after = after.rpartition(" ")[0]
    return f"{before}{text[start:end]}{after}".strip()


def _read(page: dict, brand: Brand, plain_name: str, rivals: list[tuple[str, list[str]]]) -> dict:
    try:
        html = page_preview.fetch_html(page["url"])
    except page_preview.PreviewError:
        return {**page, "status": UNKNOWN, "names": [], "quotes": {}}
    title, text = _text(html)
    named = [(name, aliases) for name, aliases in rivals if name and _match_brand(aliases, text)[0]]
    status = verdict(html, brand, plain_name)
    quotes = {name: quote(text, aliases) for name, aliases in named}
    if status == MENTIONS:
        quotes[YOU] = quote(
            text, [brand.name.lower(), plain_name.lower()] if plain_name else [brand.name.lower()]
        )
    return {
        **page,
        "title": page["title"] or title[:200],
        "status": status,
        "names": [name for name, _ in named],
        "quotes": {name: words for name, words in quotes.items() if words},
    }


def check(run: AnalysisRun, brand: Brand) -> dict:
    """{total, opened, mentions, unknown, pages, naming}: ``pages`` are the ones that leave the
    brand out, ``naming`` the ones that name the brand or a tracked competitor, with quotes."""
    pages = cited_pages(run)
    rivals = [(name, aliases) for name, _, aliases in _competitors(run)]
    name = run.brand_name or ""
    with ThreadPoolExecutor(READERS) as pool:
        done = list(pool.map(lambda p: _read(p, brand, name, rivals), pages[:MAX_READ]))
    counts = {s: sum(p["status"] == s for p in done) for s in (MENTIONS, UNKNOWN)}
    missing = [
        {k: v for k, v in p.items() if k not in ("status", "quotes")} for p in done if p["status"] == MISSING
    ]
    naming = [
        {**{k: p[k] for k in ("url", "site", "title", "answers", "names", "quotes")}, "you": you}
        for p in done
        if (you := p["status"] == MENTIONS) or p["names"]
    ]
    return {"total": len(pages), "opened": len(done), **counts, "pages": missing, "naming": naming}
