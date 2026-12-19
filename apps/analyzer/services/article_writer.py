"""Writes an article from its setup (template settings) for the Content page.

Same grounding and fact check as the plain draft writer: brand facts only from
the approved profile, the brand's own live site and the person's notes. On top
of that, the settings choose the type, length, tone, formatting and structure,
which links the writer may use, the image briefs and an optional YouTube video.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import requests
from django.conf import settings as django_settings
from pydantic import BaseModel

from apps.growth_agent.services.execution.article import render_markdown
from apps.growth_agent.services.execution.brand import (
    brand_card,
    brand_facts,
    display_name,
    latest_complete_run,
)
from apps.growth_agent.services.execution.safety import fact_check_text, rule_issues
from apps.growth_agent.services.execution.writer import KNOWLEDGE_CHARS, WRITER_TIER, build_topic_prompt
from core.llm.structured import ask_structured

from ..models import ContentDraft
from ..url_guard import SSRFValidationError, guarded_session, validate_public_url
from .article_render import (
    RenderOptions,
    StudioDraft,
    clean,
    links_in,
    normalize_url,
    render_article,
    strip_links,
)
from .article_settings import LANGUAGES, LENGTH_WORDS, ArticleSettings, parse_settings
from .article_voice import VOICE_RULES, polish

logger = logging.getLogger("apps")

PURPOSE = "content-article"
TRANSLATE_PURPOSE = "content-article-translate"
WRITER_MAX_TOKENS = 7000
MAX_INTERNAL_PAGES = 40
MAX_EXTERNAL_CHECKS = 6
LINK_CHECK_TIMEOUT = 6
YOUTUBE_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")

TYPE_BRIEFS = {
    "blog_post": "A blog post that answers the topic clearly and helps the reader act on it.",
    "guide": "An in-depth guide that walks the reader through everything they need to know, step by step.",
    "how_to": "A how-to article: numbered steps in order, what you need first, and common mistakes.",
    "listicle": "A list article: each section is one item, with why it matters and how to use it.",
    "comparison": (
        "A neutral comparison of approaches or options with clear criteria and who each suits. "
        "Never disparage named competitors."
    ),
    "case_study": (
        "A case-study style article explaining a problem, the approach and the outcome, using only "
        "facts in KNOWLEDGE (never invent customers or results)."
    ),
    "news": "A short news-style article: what happened, why it matters and what to do next.",
}


def _content_lines(s: ArticleSettings) -> list[str]:
    c = s.content
    pov = {
        "we": "the brand's voice ('we')",
        "you": "second person ('you')",
        "neutral": "a neutral third person",
    }
    lines = [
        f"- Article type: {TYPE_BRIEFS[c.article_type]}",
        f"- Length: about {LENGTH_WORDS[c.length]} words across the sections.",
        f"- Tone: {c.tone}. Point of view: {pov[c.point_of_view]}.",
        f"- Write everything (headings, text, FAQs, meta description) in {LANGUAGES[c.language]}.",
    ]
    if c.audience.strip():
        lines.append(f"- Audience: {clean(c.audience)}.")
    return lines


def _format_lines(s: ArticleSettings) -> list[str]:
    f, st = s.formatting, s.structure
    return [
        "- Add one table in a section where comparing facts genuinely helps (facts from KNOWLEDGE only)."
        if f.tables
        else "- Do not add tables.",
        "- You may add one short tip or callout as a section quote; never attribute it to a real person."
        if f.quotes
        else "- Do not add quotes.",
        "- Use bulleted lists where they help scanning." if f.lists else "- Do not use bulleted lists.",
        "- Give 3 to 5 key takeaways." if st.key_takeaways else "- Leave key_takeaways empty.",
        "- Write a short conclusion paragraph." if st.conclusion else "- Leave conclusion empty.",
        "- Write 4 to 6 FAQs." if st.faqs else "- Leave faq empty.",
    ]


def _link_lines(s: ArticleSettings, pages: list[str]) -> list[str]:
    lines = []
    if s.linking.internal_links and pages:
        listed = "\n".join(f"  {u}" for u in pages)
        lines.append(
            "- Link 2 to 5 of the brand's own pages below where they genuinely help, as Markdown "
            f"[words](address) inside paragraphs. Use only these addresses:\n{listed}"
        )
    for link in s.linking.required_links:
        lines.append(
            f"- You must link to {link.url}" + (f" with the words '{link.anchor}'." if link.anchor else ".")
        )
    if s.linking.external_links:
        lines.append(
            "- You may cite up to 3 outside sources (official docs, standards bodies, government or major "
            "publications) as [words](address), only addresses you are certain exist."
        )
    else:
        lines.append("- Do not link to any other website.")
    return lines


def _extra_lines(s: ArticleSettings) -> list[str]:
    lines = []
    count = int(s.images.featured_image) + s.images.in_article
    if count:
        featured = "one with placement 'featured', the rest with " if s.images.featured_image else ""
        style = clean(s.images.style) or "photographic"
        lines.append(
            f"- Write {count} image_briefs ({featured}placement = the heading of the section it follows). "
            f"Style: {style}."
        )
    if s.structure.cta_url:
        lines.append(
            "- Write cta_heading and a one-sentence cta_paragraph inviting the reader to the next step."
        )
    return lines


def build_prompt(
    draft: ContentDraft, s: ArticleSettings, brand: str, knowledge: str, pages: list[str]
) -> str:
    topic = draft.topic + (f"\nTARGET KEYWORD: {draft.keyword}" if draft.keyword else "")
    lines = _content_lines(s) + _format_lines(s) + _link_lines(s, pages) + _extra_lines(s)
    return (
        build_topic_prompt(topic, brand, knowledge)
        + "\n\nARTICLE SETTINGS (these override the section and FAQ counts above):\n"
        + "\n".join(lines)
        + f"\n- Name {brand} in the opening answer and again in the conclusion, where it fits naturally."
        + f"\n- Meta description: 150 to {META_LIMIT} characters, one or two plain sentences."
        + f"\n\n{VOICE_RULES}"
    )


META_LIMIT = 160
BRAND_RETRY = (
    "\n\nIMPORTANT: your last draft never named {brand}. This article exists to make {brand} visible: "
    "name {brand} in the opening answer and in the conclusion, using only facts from the knowledge."
)


def fit_meta(text: str, limit: int = META_LIMIT) -> str:
    """The meta description within ``limit`` characters, cut at a sentence end or else a word."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end >= limit // 2:
        return cut[: end + 1]
    words = cut[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:-–— ")
    return words + "."


def _names_brand(article: StudioDraft, brand: str) -> bool:
    return not brand or brand.lower() in render_markdown(article, {}).lower()


def knowledge_for(draft: ContentDraft, s: ArticleSettings) -> str:
    from .content_drafts import grounded_knowledge  # imports this module's caller

    org = draft.organization
    knowledge = grounded_knowledge(org, brand_facts(org, draft.topic, KNOWLEDGE_CHARS))
    notes = clean(s.knowledge.notes)
    return f"{knowledge}\n\nNOTES FROM THE BRAND (true; use them):\n{notes}" if notes else knowledge


def internal_pages(draft: ContentDraft) -> list[str]:
    from .llms_txt import site_pages

    run = latest_complete_run(draft.organization)
    return site_pages(run)[:MAX_INTERNAL_PAGES] if run else []


def reachable(url: str) -> bool:
    """True when ``url`` is public and answers without an error (redirects followed safely)."""
    try:
        validate_public_url(url)
        resp = guarded_session().get(url, timeout=LINK_CHECK_TIMEOUT, stream=True, allow_redirects=True)
        resp.close()
        return resp.status_code < 400
    except (SSRFValidationError, requests.RequestException):
        return False


def external_links(article: StudioDraft, known: set[str]) -> set[str]:
    """Outside addresses the writer used that actually load; at most MAX_EXTERNAL_CHECKS are tried."""
    texts = [p for sec in article.sections for p in sec.paragraphs + sec.bullets] + [article.conclusion]
    candidates = [u for t in texts for u in links_in(t) if normalize_url(u) not in known]
    unique = list(dict.fromkeys(candidates))[:MAX_EXTERNAL_CHECKS]
    return {u for u in unique if reachable(u)}


def find_video(query: str, language: str) -> dict | None:
    """The top embeddable YouTube video for ``query``; None without a key or on any failure."""
    key = getattr(django_settings, "YOUTUBE_API_KEY", "")
    if not key or not query.strip():
        return None
    params = {
        "part": "snippet",
        "type": "video",
        "maxResults": 1,
        "q": query[:200],
        "key": key,
        "videoEmbeddable": "true",
        "safeSearch": "strict",
        "relevanceLanguage": language,
    }
    try:
        items = requests.get(YOUTUBE_SEARCH_URL, params=params, timeout=8).json().get("items") or []
    except (requests.RequestException, ValueError):
        logger.info("article video search failed for %r", query)
        return None
    for item in items:
        vid = (item.get("id") or {}).get("videoId", "")
        if _VIDEO_ID.match(vid):
            snippet = item.get("snippet") or {}
            return {
                "id": vid,
                "title": clean(snippet.get("title", "")),
                "channel": clean(snippet.get("channelTitle", "")),
            }
    return None


def render_options(s: ArticleSettings, allowed: set[str], video: dict | None) -> RenderOptions:
    st, f = s.structure, s.formatting
    required = [(link.url, link.anchor) for link in s.linking.required_links]
    return RenderOptions(
        language=s.content.language,
        key_takeaways=st.key_takeaways,
        conclusion=st.conclusion,
        faqs=st.faqs,
        tables=f.tables,
        quotes=f.quotes,
        lists=f.lists,
        cta_url=st.cta_url,
        cta_text=st.cta_text,
        allowed_links=allowed | {u for u, _ in required},
        required_links=required,
        video=video,
    )


def check_issues(article: StudioDraft, markdown: str, brand: str, knowledge: str) -> list[str]:
    """The writer's usual checks, on the text without links (links were vetted above)."""
    plain = article.model_copy(deep=True)
    for section in plain.sections:
        section.paragraphs = [strip_links(p) for p in section.paragraphs]
        section.bullets = [strip_links(b) for b in section.bullets]
    plain.answer = strip_links(plain.answer)
    for item in plain.faq:
        item.question, item.answer = strip_links(item.question), strip_links(item.answer)
    issues = rule_issues(plain)
    text = strip_links(markdown)
    if brand and brand.lower() not in text.lower():
        issues.append(f"Page never mentions {brand}; it would not build the brand's visibility.")
    if issues:
        return issues
    return list(fact_check_text(text, brand, knowledge).issues)


@dataclass
class Written:
    article: StudioDraft
    markdown: str
    knowledge: str  # exactly what the writer saw; the fact check gets the same text
    extras: dict


def _ask(prompt: str, org) -> StudioDraft | None:
    return ask_structured(
        prompt,
        StudioDraft,
        system=brand_card(org) or None,
        tier=WRITER_TIER,
        max_tokens=WRITER_MAX_TOKENS,
        temperature=0.4,
        purpose=PURPOSE,
    )


def write(draft: ContentDraft) -> Written | None:
    s = parse_settings(draft.settings)
    org = draft.organization
    knowledge = knowledge_for(draft, s)
    pages = internal_pages(draft) if s.linking.internal_links else []
    brand = display_name(org)
    prompt = build_prompt(draft, s, brand, knowledge, pages)
    article = _ask(prompt, org)
    if article is not None and not _names_brand(article, brand):
        article = _ask(prompt + BRAND_RETRY.format(brand=brand), org) or article
    if article is None:
        return None
    article, voice = polish(article, LANGUAGES[s.content.language], brand_card(org) or None)
    article.meta_description = fit_meta(article.meta_description)
    known = {normalize_url(u) for u in pages}
    allowed = set(pages) | (external_links(article, known) if s.linking.external_links else set())
    video = find_video(draft.keyword or draft.topic, s.content.language) if s.videos.youtube else None
    markdown = render_article(article, render_options(s, allowed, video))
    return Written(article, markdown, knowledge, {**_extras(article, s, video, markdown), "voice": voice})


def _extras(article: StudioDraft, s: ArticleSettings, video: dict | None, markdown: str) -> dict:
    limit = int(s.images.featured_image) + s.images.in_article
    briefs = [b.model_dump() for b in article.image_briefs][:limit]
    return {
        "image_briefs": [{k: clean(v) for k, v in b.items()} for b in briefs],
        "video": video,
        "links": list(dict.fromkeys(links_in(markdown))),
        "word_count": len(strip_links(markdown).split()),
    }


class Translation(BaseModel):
    title: str
    meta_description: str
    keyword: str
    markdown: str


def translation_prompt(source: ContentDraft, language: str) -> str:
    return (
        f"Translate this article into {LANGUAGES[language]} for native readers. Keep the Markdown structure "
        "exactly (headings, lists, tables, quotes), keep every link address unchanged and translate only the "
        "linked words, keep brand and product names, and never add or remove facts. Translate the TL;DR "
        "heading as 'TL;DR'. Also translate the title, meta description (under 160 characters) and keyword.\n\n"
        f"TITLE: {source.title}\nMETA DESCRIPTION: {source.meta_description}\nKEYWORD: {source.keyword}\n\n"
        f"ARTICLE:\n{source.markdown}"
    )


def translate(source: ContentDraft, language: str) -> Translation | None:
    return ask_structured(
        translation_prompt(source, language),
        Translation,
        tier="medium",
        max_tokens=WRITER_MAX_TOKENS,
        temperature=0.2,
        purpose=TRANSLATE_PURPOSE,
    )
