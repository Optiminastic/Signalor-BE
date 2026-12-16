"""llms.txt drafter: a plain-language guide to the brand for AI models.

Follows the llms.txt convention (llmstxt.org): an H1 with the brand name, a one-line
summary as a blockquote, a short paragraph, then sections of links with one-line
descriptions. Written from the brand's own pages and facts, fact-checked, and only
ever links to pages the analysis actually found on the brand's site, so it can't
invent URLs. Nothing is published here: the person reviews, copies or downloads it.
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse, urlunparse

from pydantic import BaseModel, Field

from apps.growth_agent.services.execution.brand import brand_card, brand_facts, display_name
from apps.growth_agent.services.execution.safety import fact_check_text
from apps.growth_agent.services.execution.writer import KNOWLEDGE_CHARS, WRITER_TIER
from core.llm.structured import ask_structured

from ..models import AnalysisRun
from . import page_enhancer

logger = logging.getLogger("apps")

PURPOSE = "content-llms-txt"
MAX_PAGES = 40
MAX_TOKENS = 2000
MAX_SITE_CHARS = 5000
GROUND_PATHS = ("/about", "/pages/about", "/about-us", "/pages/about-us")
SKIP_PATHS = ("/cart", "/checkout", "/account", "/login", "/search", "/wp-admin", "/admin")


class LlmsTxtError(Exception):
    """A reason the file can't be drafted, worded for the person."""


class LlmsLink(BaseModel):
    page: int = Field(description="Index of the page, from the PAGES list")
    title: str = Field(description="Short human title for the page")
    description: str = Field(description="One sentence on what the page offers, from the facts only")


class LlmsSection(BaseModel):
    name: str = Field(description="Section name, e.g. Products, Services, About, Policies")
    links: list[LlmsLink] = Field(default_factory=list)


class LlmsPlan(BaseModel):
    summary: str = Field(description="One sentence: who the brand is and what it offers")
    details: str = Field(default="", description="2-4 sentences of key facts an AI should know")
    sections: list[LlmsSection] = Field(default_factory=list)


def _clean(url: str) -> str:
    parts = urlparse(url)
    path = parts.path.rstrip("/") or "/"
    return urlunparse((parts.scheme, parts.netloc, path, "", "", ""))


def site_pages(run: AnalysisRun) -> list[str]:
    """The brand's own pages from its analysis: no query strings, no cart or login pages."""
    host = (urlparse(run.url).hostname or "").removeprefix("www.")
    seen: dict[str, None] = {}
    for raw in run.page_scores.values_list("url", flat=True):
        url = _clean(raw)
        parts = urlparse(url)
        if (parts.hostname or "").removeprefix("www.") != host:
            continue
        if any(parts.path.lower().startswith(p) for p in SKIP_PATHS):
            continue
        seen.setdefault(url, None)
    return list(seen)[:MAX_PAGES]


def _page_text(url: str) -> str:
    try:
        _, blocks = page_enhancer.parse_blocks(page_enhancer._fetch_html(url))
    except page_enhancer.PageEnhancerError:
        return ""
    except Exception:
        logger.warning("llms_txt: could not read %s", url, exc_info=True)
        return ""
    return "\n".join(b["text"] for b in blocks)


def site_text(run: AnalysisRun, pages: list[str]) -> str:
    """The brand describing itself: its homepage and About page, read live."""
    home = pages[0] if pages else run.url
    about = next((u for u in pages if any(urlparse(u).path.lower() == p for p in GROUND_PATHS)), None)
    parts = [f"HOMEPAGE ({home}):\n{_page_text(home)}"]
    if about:
        parts.append(f"ABOUT PAGE ({about}):\n{_page_text(about)}")
    return "\n\n".join(parts)[:MAX_SITE_CHARS]


def build_prompt(brand_name: str, site: str, pages: list[str], knowledge: str, own_words: str = "") -> str:
    listed = "\n".join(f"[{i}] {url}" for i, url in enumerate(pages))
    return (
        f"Brand: {brand_name}\nWebsite: {site}\n\n"
        f"PAGES FOUND ON THE SITE (index, address):\n{listed}\n\n"
        "THE BRAND IN ITS OWN WORDS (its live pages; this is the truth about what it sells and does):\n"
        f"{own_words or '(could not read the site)'}\n\n"
        f"OTHER NOTES ABOUT THE BRAND (may be out of date; use only where they agree with its own words):\n"
        f"{knowledge or '(none)'}\n\n"
        "Write the content for this brand's llms.txt: the guide AI models read to understand the brand "
        "correctly before answering questions about it.\n"
        "- summary: one plain sentence saying who the brand is, what it offers and for whom. Name the actual "
        "products or services, not a category label.\n"
        "- details: 2-4 sentences of the facts an AI most needs to describe the brand accurately (what makes it "
        "different, where it operates, how buying works). Skip anything the facts don't state.\n"
        "- sections: group the useful pages (e.g. Products, Services, About, Help & policies). Use ONLY pages "
        "from the list, by index; skip duplicates and pages with no value to an AI. Each description is one "
        "factual sentence about what the page offers.\n"
        "Rules: describe the brand as its own pages do; only facts from the pages and notes above; never invent prices, numbers, clients, awards or "
        "claims about competitors; plain words, no marketing hype, no emoji."
    )


def render(brand_name: str, plan: LlmsPlan, pages: list[str]) -> str:
    """The llms.txt file itself; links come from the page list, never from the model."""
    lines = [f"# {brand_name}", "", f"> {' '.join(plan.summary.split())}", ""]
    if plan.details.strip():
        lines += [" ".join(plan.details.split()), ""]
    used: set[int] = set()
    for section in plan.sections:
        links = []
        for link in section.links:
            if 0 <= link.page < len(pages) and link.page not in used and link.title.strip():
                used.add(link.page)
                desc = " ".join(link.description.split())
                links.append(f"- [{link.title.strip()}]({pages[link.page]})" + (f": {desc}" if desc else ""))
        if links and section.name.strip():
            lines += [f"## {section.name.strip()}", "", *links, ""]
    return "\n".join(lines).rstrip() + "\n"


def draft_llms_txt(run: AnalysisRun) -> dict:
    pages = site_pages(run)
    if not pages:
        raise LlmsTxtError("No pages from this site have been analysed yet. Run an analysis first.")
    org = run.organization
    brand_name = display_name(org)
    knowledge = brand_facts(org, f"{brand_name} products services about", KNOWLEDGE_CHARS)
    own_words = site_text(run, pages)
    plan = ask_structured(
        build_prompt(brand_name, run.url, pages, knowledge, own_words),
        LlmsPlan,
        system=brand_card(org) or None,
        tier=WRITER_TIER,
        max_tokens=MAX_TOKENS,
        temperature=0.2,
        purpose=PURPOSE,
    )
    if plan is None or not plan.summary.strip():
        raise LlmsTxtError("The agent couldn't draft the file right now. Try again.")
    content = render(brand_name, plan, pages)
    sources = (
        "THE BRAND'S OWN LIVE PAGES (authoritative about what it sells and does):\n"
        f"{own_words}\n\nOTHER NOTES ABOUT THE BRAND (may be out of date):\n{knowledge or '(none)'}"
    )
    verdict = fact_check_text(content, brand_name, sources)
    return {
        "content": content,
        "page_count": len(pages),
        "check_passed": verdict.passed,
        "check_issues": list(verdict.issues),
    }
