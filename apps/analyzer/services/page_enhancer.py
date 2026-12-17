"""Page Enhancer: whole-page copy suggestions for one of the brand's live pages.

Reads the page's visible headings, paragraphs and list items, asks the brand-
grounded writer which of them to rewrite so AI engines can quote the page and it
answers what buyers ask, then fact-checks the rewrites against the same brand
knowledge. Suggestions are returned, never applied here: the person picks which
to apply through the editor's existing route (WordPress/Shopify or a GitHub PR).
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from apps.growth_agent.services.execution.brand import brand_card, brand_facts, display_name
from apps.growth_agent.services.execution.safety import fact_check_text
from apps.growth_agent.services.execution.writer import KNOWLEDGE_CHARS, WRITER_TIER
from core.llm.structured import ask_structured

from ..models import AnalysisRun, PromptTrack
from ..url_guard import SSRFValidationError, guarded_session, validate_public_url

logger = logging.getLogger("apps")

PURPOSE = "content-page-enhancer"
TEXT_TAGS = ("h1", "h2", "h3", "p", "li")
SKIP_PARENTS = ("nav", "header", "footer", "script", "style", "noscript", "form")
MIN_BLOCK_CHARS = 20
MAX_BLOCK_CHARS = 600
MAX_BLOCKS = 40
MAX_SUGGESTIONS = 8
MAX_PROMPTS = 10
FETCH_TIMEOUT = 15
MAX_TOKENS = 3000


class PageEnhancerError(Exception):
    """A reason the page can't be enhanced, worded for the person."""


class Edit(BaseModel):
    block: int = Field(description="Index of the block to rewrite, from the BLOCKS list")
    new_text: str = Field(description="The rewritten text, plain text only")
    reason: str = Field(description="One short sentence on why this helps")


class EnhancePlan(BaseModel):
    edits: list[Edit] = Field(default_factory=list)


def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_brand_page(run: AnalysisRun, url: str) -> bool:
    """Only the brand's own site may be read and edited from its Content page."""
    return bool(_host(url)) and _host(url) == _host(run.url or "")


def parse_blocks(html: str | bytes) -> tuple[str, list[dict]]:
    """(page title, the visible text blocks worth improving), in page order, deduped."""
    soup = BeautifulSoup(html or "", "lxml")
    for junk in soup(["script", "style", "noscript", "template"]):
        junk.decompose()
    title = (soup.title.get_text(" ", strip=True) if soup.title else "")[:200]
    root = soup.find("main") or soup.body or soup
    blocks: list[dict] = []
    seen: set[str] = set()
    for el in root.find_all(TEXT_TAGS):
        if el.find_parent(SKIP_PARENTS) or el.find(TEXT_TAGS):
            continue
        text = " ".join(el.get_text(" ", strip=True).split())
        heading = el.name in ("h1", "h2", "h3")
        if (not heading and len(text) < MIN_BLOCK_CHARS) or len(text) > MAX_BLOCK_CHARS or not text:
            continue
        if text.lower() in seen:
            continue
        seen.add(text.lower())
        blocks.append({"index": len(blocks), "tag": el.name, "text": text})
        if len(blocks) >= MAX_BLOCKS:
            break
    return title, blocks


# 406 and 429 are what bot firewalls (Akamai, Cloudflare) answer an automated reader with.
BLOCKED_STATUSES = (401, 403, 406, 429)
REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; SignalorBot/1.0)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
BLOCKED_MESSAGE = (
    "Your site's firewall blocked our page reader. Allow SignalorBot in your firewall or "
    "Cloudflare bot settings, or connect WordPress or Shopify so we can read the page through it."
)


def _fetch_html(url: str) -> bytes:
    try:
        validate_public_url(url)
        session = guarded_session()
        try:
            resp = session.get(
                url,
                timeout=FETCH_TIMEOUT,
                headers=REQUEST_HEADERS,
            )
        finally:
            session.close()
    except (requests.RequestException, SSRFValidationError) as exc:
        logger.info("page enhancer could not fetch %s: %s", url, exc)
        raise PageEnhancerError("Couldn't open that page. Check it loads publicly and try again.") from exc
    if resp.status_code in BLOCKED_STATUSES:
        raise PageEnhancerError(BLOCKED_MESSAGE)
    if resp.status_code >= 400:
        raise PageEnhancerError(f"The page answered with an error ({resp.status_code}).")
    # Raw bytes: BeautifulSoup reads the page's own charset; requests often guesses wrong.
    return resp.content


def _prompts(run: AnalysisRun) -> list[str]:
    return list(
        PromptTrack.objects.filter(analysis_run=run).values_list("prompt_text", flat=True)[:MAX_PROMPTS]
    )


# Words that make copy read as machine-written; the brief bans them outright.
GENERIC_PHRASES = (
    "elevate",
    "unlock",
    "seamless",
    "cutting-edge",
    "state-of-the-art",
    "world-class",
    "leverage",
    "delve",
    "game-changer",
    "revolutionize",
    "in today's",
    "look no further",
    "one-stop",
    "tailored solutions",
    "high-quality",
    "top-notch",
    "best-in-class",
    "whether you're",
)

ENHANCER_ROLE = (
    "You are the senior brand copywriter and PR lead for this brand. You know its product, its "
    "customers and its voice, and you are polishing its own website. You write like the brand's best "
    "marketer on a good day: concrete, confident, human, and unmistakably this brand. You never write "
    "copy that could sit on a competitor's site unchanged."
)


def enhancer_system(brand_card_text: str) -> str:
    """The role, then the brand card (positioning, audience, voice) as background."""
    if not brand_card_text:
        return ENHANCER_ROLE
    return f"{ENHANCER_ROLE}\n\nBRAND NOTES (background; the live page wins where they disagree):\n{brand_card_text}"


def build_prompt(brand_name: str, page: dict, knowledge: str, prompts: list[str]) -> str:
    listed = "\n".join(f"[{b['index']}] <{b['tag']}> {b['text']}" for b in page["blocks"])
    asked = "\n".join(f"- {p}" for p in prompts) or "(none tracked yet)"
    banned = ", ".join(GENERIC_PHRASES)
    return (
        f"Brand: {brand_name}\nPage on the brand's own site: {page['url']}\n"
        f"Page title: {page['title'] or '(none)'}\n\n"
        "THE PAGE (index, tag, current text). This is the brand speaking for itself: it is the truth about "
        "what the brand sells, how it works and how it sounds. If the brand notes or knowledge describe the "
        "brand differently, trust the page.\n"
        f"{listed}\n\n"
        f"WHAT BUYERS ASK AI ENGINES (answer these where the page can):\n{asked}\n\n"
        f"MORE FACTS FROM THE BRAND'S SITE (use only where they agree with the page):\n{knowledge or '(none)'}\n\n"
        "YOUR BRIEF\n"
        f"Pick up to {MAX_SUGGESTIONS} blocks where a rewrite would clearly sell better and be easier for AI "
        "engines to quote. Leave strong blocks alone; fewer, sharper suggestions beat many small ones.\n"
        "1. Sound like this brand. Match the page's own tone and vocabulary. Keep its signature lines, "
        "craft words and personality (taglines, how it describes its process, its name for things); build "
        "on them, never flatten them into category boilerplate.\n"
        "2. Be specific to this brand. Name its actual products, process, materials, place, audience and "
        "proof points that the page or facts state. Every rewrite must contain at least one detail only "
        "this brand could claim.\n"
        "3. Sell the benefit. Say what the buyer gets and why this brand, in the buyer's words, then back it "
        "with the concrete detail.\n"
        "4. Answer buyers' questions directly where a block is the natural place: lead with the answer in "
        "one clear sentence so an AI engine can quote it as is.\n"
        "5. Keep each block's job and size: headings stay short and punchy (under about 10 words), "
        "paragraphs stay paragraphs, list items stay list items, at most about 1.5 times the original "
        "length.\n"
        "6. Never invent facts: no numbers, prices, delivery times, client names, awards, guarantees or "
        "competitor claims that the page or facts don't state. If a block needs a fact you don't have, "
        "skip it.\n"
        f"7. Never use these generic phrases: {banned}. No hype, no exclamation marks, no emoji, no links, "
        "no markup.\n\n"
        "For each suggestion, the reason is one sentence for the brand's marketing team naming the angle "
        "(e.g. 'Leads with the hand-pulled process buyers ask about, so AI answers can quote it'), never "
        "a generic 'improves clarity'."
    )


def fact_check_sources(page_blocks: list[dict], knowledge: str) -> str:
    """The live page first and authoritative, then the wider brand facts."""
    page_text = "\n".join(b["text"] for b in page_blocks)
    return (
        "THE BRAND'S OWN LIVE PAGE (authoritative about what the brand sells and does; where other notes "
        f"disagree, this page is correct):\n{page_text}\n\n"
        f"OTHER NOTES ABOUT THE BRAND (may be out of date):\n{knowledge or '(none)'}"
    )


def _suggestions(plan: EnhancePlan, blocks: list[dict]) -> list[dict]:
    out: list[dict] = []
    used: set[int] = set()
    for edit in plan.edits:
        new_text = " ".join(edit.new_text.split())
        if not (0 <= edit.block < len(blocks)) or edit.block in used or not new_text:
            continue
        block = blocks[edit.block]
        if new_text == block["text"] or len(new_text) > MAX_BLOCK_CHARS * 2:
            continue
        used.add(edit.block)
        out.append(
            {
                "id": len(out),
                "tag": block["tag"],
                "current": block["text"],
                "proposed": new_text,
                "reason": edit.reason.strip()[:300],
            }
        )
        if len(out) >= MAX_SUGGESTIONS:
            break
    return out


def enhance_page(run: AnalysisRun, url: str) -> dict:
    if not is_brand_page(run, url):
        raise PageEnhancerError("Pick a page on this brand's own site.")
    title, blocks = parse_blocks(_fetch_html(url))
    if not blocks:
        raise PageEnhancerError("Couldn't find any text on this page to improve.")
    org = run.organization
    knowledge = brand_facts(org, title or url, KNOWLEDGE_CHARS)
    brand_name = display_name(org)
    page = {"url": url, "title": title, "blocks": blocks}
    plan = ask_structured(
        build_prompt(brand_name, page, knowledge, _prompts(run)),
        EnhancePlan,
        system=enhancer_system(brand_card(org)),
        tier=WRITER_TIER,
        max_tokens=MAX_TOKENS,
        temperature=0.5,
        purpose=PURPOSE,
    )
    if plan is None:
        raise PageEnhancerError("The agent couldn't suggest changes right now. Try again.")
    suggestions = _suggestions(plan, blocks)
    sources = fact_check_sources(blocks, knowledge)
    verdict = fact_check_text("\n\n".join(s["proposed"] for s in suggestions), brand_name, sources)
    return {
        "url": url,
        "title": title,
        "suggestions": suggestions,
        "check_passed": verdict.passed if suggestions else True,
        "check_issues": list(verdict.issues) if suggestions else [],
    }
