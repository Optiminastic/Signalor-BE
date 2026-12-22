"""Ideas for a brand page from the pages AI engines cite for its buyer questions.

The Page Enhancer's line rewrites only work with what a page already says. This adds
what it is missing: for the buyer questions that fit the page, it takes the pages the
AI engines cited most in the brand's latest analysis, reads them as a browser does,
and keeps only their outline (headings, the questions they answer, FAQ, tables,
lists, structured data). A model then compares that outline with the brand's page
and suggests up to ``MAX_IDEAS`` additions, each with the reference pages that do it.

The references are evidence, never a source of copy: only their outlines reach the
model, drafts use the brand's own page and facts, and a missing fact is asked of the
owner instead of invented. Any failure here leaves the scan as it was (no ideas).
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from django.core.cache import cache
from django.db import close_old_connections
from django.db.models import Count
from pydantic import BaseModel, Field

from core.llm.structured import ask_structured

from ..models import AnalysisRun, PromptCitation
from ..site_audit.client import SiteAuditClient, SiteAuditError, renderer_configured
from . import page_enhancer
from .page_sections import Section

logger = logging.getLogger(__name__)

MAX_REFERENCES = 4
MAX_CANDIDATES = 8
MAX_PROMPTS = 3
MAX_IDEAS = 5
MAX_HEADINGS = 30
OUTLINE_TTL = 7 * 24 * 60 * 60  # a week: rescans stay fast, outlines change slowly
READERS = 3
# Places whose pages are posts, videos or listings, not pages a brand can learn a
# structure from (and that usually refuse automated visits).
SKIP_DOMAINS = (
    "youtube.com",
    "reddit.com",
    "quora.com",
    "facebook.com",
    "instagram.com",
    "x.com",
    "twitter.com",
    "linkedin.com",
    "tiktok.com",
    "pinterest.com",
    "amazon.",
    "google.",
)
STOPWORDS = frozenset(
    "what which where when best with from that this your have does about near most should good "
    "great find under over into they them their there more than for and the are how can buy".split()
)
KINDS = ("faq", "table", "specs", "steps", "summary", "section", "schema")


class Idea(BaseModel):
    kind: str = Field(description="One of: " + ", ".join(KINDS))
    title: str = Field(description="Short name of the addition, e.g. 'FAQ: delivery and returns'")
    where: str = Field(description="Where on the page, e.g. 'After section 3 (Gifts)' or 'Top of the page'")
    why: str = Field(description="One sentence: what the cited pages do that this page doesn't")
    evidence: list[int] = Field(default_factory=list, description="Numbers of the REFERENCES that do it")
    draft: str = Field(default="", description="The addition, written for this brand from its own facts")
    missing: str = Field(default="", description="Facts the owner must give before it can be written")


class Ideas(BaseModel):
    ideas: list[Idea] = Field(default_factory=list)


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 3 and w not in STOPWORDS}


def relevant_prompts(prompts: list[str], page_text: str) -> list[str]:
    """The buyer questions closest to what the page is about (most shared words first)."""
    page = _words(page_text)
    scored = sorted(((len(_words(p) & page), i, p) for i, p in enumerate(prompts)), reverse=True)
    picked = [p for score, _, p in scored if score > 0][:MAX_PROMPTS]
    return picked or prompts[:MAX_PROMPTS]


def _skipped(domain: str, own: str) -> bool:
    host = domain.lower().removeprefix("www.")
    if not host or host == own or host.endswith("." + own):
        return True
    return any(host == s or host.endswith("." + s) or host.startswith(s) for s in SKIP_DOMAINS)


def cited_pages(run: AnalysisRun, prompts: list[str]) -> list[dict]:
    """The pages AI engines cited most for these prompts in this run, one per site."""
    rows = (
        PromptCitation.objects.filter(
            prompt_result__prompt_track__analysis_run=run,
            prompt_result__prompt_track__prompt_text__in=prompts,
            prompt_result__prompt_track__deleted_at__isnull=True,
            is_brand=False,
        )
        .values("url", "domain", "title")
        .annotate(cited=Count("id"))
        .order_by("-cited", "url")[:60]
    )
    own, seen, out = _host(run.url or ""), set(), []
    for row in rows:
        domain = _host(row["url"]) or row["domain"]
        if domain in seen or _skipped(domain, own):
            continue
        seen.add(domain)
        out.append({"url": row["url"], "domain": domain, "title": row["title"][:160], "cited": row["cited"]})
    return out[:MAX_CANDIDATES]


def _html(url: str) -> str:
    if renderer_configured():
        return SiteAuditClient.from_settings().render(url)
    raw = page_enhancer._fetch_html(url)
    return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw


def _schema_types(soup: BeautifulSoup) -> list[str]:
    types: set[str] = set()
    for tag in soup.find_all("script", type="application/ld+json"):
        found = re.findall(r'"@type"\s*:\s*"([A-Za-z]+)"', tag.string or "")
        types.update(found)
    return sorted(types)[:10]


def outline(html: str) -> dict:
    """A page's structure only: headings, questions, FAQ, tables, lists and schema types."""
    soup = BeautifulSoup(html or "", "lxml")
    schema = _schema_types(soup)
    for junk in soup(["script", "style", "noscript", "template", "nav", "footer", "header"]):
        junk.decompose()
    heads = [" ".join(h.get_text(" ", strip=True).split())[:120] for h in soup.find_all(["h1", "h2", "h3"])]
    heads = [h for h in heads if h][:MAX_HEADINGS]
    lists = [ul for ul in soup.find_all(["ul", "ol"]) if len(ul.find_all("li", recursive=False)) >= 3]
    text = soup.get_text(" ", strip=True)
    return {
        "headings": heads,
        "questions": [h for h in heads if h.endswith("?")][:12],
        "tables": len(soup.find_all("table")),
        "lists": len(lists),
        "faq": "FAQPage" in schema or any(re.search(r"\bfaq|frequently asked", h, re.I) for h in heads),
        "schema": schema,
        "words": len(text.split()),
    }


def read_outline(url: str) -> dict | None:
    """A cited page's outline, cached for a week; None when it can't be read."""
    key = f"ref-outline:v1:{url}"
    cached = cache.get(key)
    if cached is not None:
        return cached or None
    try:
        found = outline(_html(url))
    except (SiteAuditError, page_enhancer.PageEnhancerError, ValueError) as exc:
        logger.info("reference page unreadable %s: %s", url, exc)
        found = {}
    finally:
        close_old_connections()
    if found and not found["headings"]:
        found = {}
    cache.set(key, found, OUTLINE_TTL)
    return found or None


def _read_all(pages: list[dict]) -> list[dict]:
    with ThreadPoolExecutor(READERS) as pool:
        outlines = list(pool.map(lambda p: read_outline(p["url"]), pages))
    return [{**p, "outline": o} for p, o in zip(pages, outlines, strict=True) if o][:MAX_REFERENCES]


def _our_page(sections: list[Section]) -> str:
    return "\n".join(
        f"SECTION {s.index}: {s.heading} ({s.format_label}): "
        + " / ".join(b["text"][:90] for b in s.blocks[:4])
        for s in sections
    )


def build_prompt(context: dict, sections: list[Section], refs: list[dict], prompts: list[str]) -> str:
    listed = "\n\n".join(
        f"REFERENCE {i + 1}: {r['domain']} (cited {r['cited']}x)\n{json.dumps(r['outline'])}"
        for i, r in enumerate(refs)
    )
    asked = "\n".join(f"- {p}" for p in prompts)
    return (
        f"Brand: {context['brand']}\nPage: {context['url']}\n\n"
        f"BUYER QUESTIONS THIS PAGE SHOULD ANSWER:\n{asked}\n\n"
        f"THE BRAND'S PAGE, AS SECTIONS:\n{_our_page(sections)}\n\n"
        "REFERENCES: outlines of the pages AI engines cite for these questions (structure only):\n"
        f"{listed}\n\n"
        f"FACTS FROM THE BRAND'S SITE:\n{context.get('knowledge') or '(none)'}\n\n"
        f"YOUR BRIEF: suggest up to {MAX_IDEAS} additions the references have and this page lacks, most "
        "useful first: an FAQ answering the buyer questions, a comparison or specs table, how-to steps, "
        "a short direct answer near the top, a missing topic section, or structured data (schema).\n"
        f"- kind: one of {', '.join(KINDS)}. where: the spot on THIS page, naming a section number.\n"
        "- why: one plain sentence naming the sites (by domain, never 'Reference 1') that do it and what "
        "this page misses.\n"
        "- evidence: the REFERENCE numbers that do it.\n"
        "- draft: write the addition for this brand using ONLY the brand's page and facts above. For an "
        "FAQ, write 'Q: ...' and 'A: ...' lines; for a table, 'Column | Column' rows. Never copy or "
        "paraphrase a reference, never invent prices, numbers, dates, policies or claims.\n"
        "- missing: when a fact the addition needs isn't in the page or facts, leave that part out of the "
        "draft and name the facts here (e.g. 'delivery times by city').\n"
        "- Skip anything this page already has. Return no ideas rather than weak ones."
    )


REF_RE = re.compile(r"\b[Rr]eferences?\s+(\d+(?:\s*(?:,|and|&)\s*\d+)*)")


def named(text: str, refs: list[dict]) -> str:
    """'References 1 and 2' as the sites' domains, for an owner who never saw the numbers."""

    def sites(match: re.Match) -> str:
        nums = [int(n) for n in re.findall(r"\d+", match.group(1))]
        names = [refs[n - 1]["domain"] for n in nums if 1 <= n <= len(refs)]
        return " and ".join(names) if names else match.group(0)

    return REF_RE.sub(sites, text)


def _clean(ideas: Ideas, refs: list[dict]) -> list[dict]:
    out = []
    for idea in ideas.ideas[:MAX_IDEAS]:
        evidence = sorted({i for i in idea.evidence if 1 <= i <= len(refs)})
        if not idea.title.strip() or not evidence:
            continue  # an idea no cited page backs is not one we show
        out.append(
            {
                "kind": idea.kind if idea.kind in KINDS else "section",
                "title": idea.title.strip()[:120],
                "where": idea.where.strip()[:120],
                "why": named(" ".join(idea.why.split()), refs)[:280],
                "evidence": [refs[i - 1]["domain"] for i in evidence],
                "draft": idea.draft.strip()[:2500],
                "missing": " ".join(idea.missing.split())[:240],
            }
        )
    return out


def reference_ideas(run: AnalysisRun, context: dict, sections: list[Section]) -> dict:
    """{"prompts", "pages", "ideas"} for the page; empty lists when there's nothing to learn from."""
    empty: dict = {"prompts": [], "pages": [], "ideas": []}
    try:
        prompts = relevant_prompts(context.get("prompts") or [], " ".join(s.text for s in sections))
        refs = _read_all(cited_pages(run, prompts)) if prompts else []
        if not refs:
            return {**empty, "prompts": prompts}
        ideas = ask_structured(
            build_prompt(context, sections, refs, prompts),
            Ideas,
            tier="strong",
            max_tokens=3000,
            temperature=0.3,
            purpose="content-page-references",
        )
        pages = [{"url": r["url"], "domain": r["domain"], "title": r["title"]} for r in refs]
        return {"prompts": prompts, "pages": pages, "ideas": _clean(ideas, refs) if ideas else []}
    except Exception:  # noqa: BLE001 - ideas are extra; the scan must never fail because of them
        logger.exception("reference ideas failed for %s", context.get("url"))
        return empty
    finally:
        close_old_connections()
