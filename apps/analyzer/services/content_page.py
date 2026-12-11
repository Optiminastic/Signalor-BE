"""The layout of an agent-written page on the Content page.

Page text (Markdown, editable):

    ## TL;DR                       direct 2-3 sentence answer, the part AI engines quote
    ## Introduction                40-50 words that set up the page for the reader
    ## Contents                    links to the sections; built here from the headings,
                                   never by the AI; left out on short pages
    ## <section> ...
    ## Frequently asked questions  optional per draft; always the last section

The byline (the brand's author), dates and keyword row sit above the page in the
editor and come from data, not from the AI, so they're never invented.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from apps.growth_agent.services.execution.article import ArticleDraft, FaqItem

TLDR = "TL;DR"
INTRO = "Introduction"
INTRO_WORDS = (40, 50)
# A little slack before flagging: the writer can't count exactly.
INTRO_FLAG_BELOW, INTRO_FLAG_ABOVE = 35, 60
STAGES = ("awareness", "evaluation", "decision")
CONTENTS = "Contents"
FAQ = "Frequently asked questions"
MIN_SECTIONS_FOR_CONTENTS = 3


class Funnel(BaseModel):
    """How strongly the keyword's searchers sit in each buying stage, in percent."""

    awareness: int = Field(description="Percent searching to learn about the problem or topic (TOFU)")
    evaluation: int = Field(description="Percent comparing options or methods (MOFU)")
    decision: int = Field(description="Percent ready to choose or buy (BOFU)")


class PageDraft(ArticleDraft):
    """The writer's output for a Content Studio page: the article plus intro, keyword and funnel."""

    introduction: str = Field(description="40 to 50 words introducing the page, after the TL;DR")
    primary_keyword: str = Field(description="The single search keyword this page should rank for, 2-6 words")
    funnel: Funnel


def funnel_split(funnel: Funnel | None) -> dict:
    """Whole percentages that add up to 100; {} when there's nothing sensible."""
    if funnel is None:
        return {}
    raw = {k: max(0, int(getattr(funnel, k) or 0)) for k in STAGES}
    total = sum(raw.values())
    if total == 0:
        return {}
    split = {k: round(v * 100 / total) for k, v in raw.items()}
    top = max(split, key=split.get)
    split[top] += 100 - sum(split.values())
    return split


def intro_issue(introduction: str) -> str | None:
    words = len(introduction.split())
    if INTRO_FLAG_BELOW <= words <= INTRO_FLAG_ABOVE:
        return None
    low, high = INTRO_WORDS
    return f"The introduction is {words} words; aim for {low}-{high}."


_H2 = re.compile(r"^## (.+?)\s*$", re.M)


def _clean(text: str) -> str:
    return " ".join((text or "").split())


def anchor(heading: str) -> str:
    """GitHub-style heading anchor: "Why prints fade?" -> "why-prints-fade"."""
    slug = re.sub(r"[^\w\s-]", "", heading.lower()).strip()
    return re.sub(r"[\s]+", "-", slug)


def faq_block(faq: list[dict]) -> str:
    lines = [f"## {FAQ}", ""]
    for item in faq:
        lines += [f"### {_clean(item.get('question', ''))}", "", _clean(item.get("answer", "")), ""]
    return "\n".join(lines).rstrip()


def render_page(article: ArticleDraft, *, include_faq: bool) -> str:
    lines = [f"## {TLDR}", "", _clean(article.answer), ""]
    intro = _clean(getattr(article, "introduction", ""))
    if intro:
        lines += [f"## {INTRO}", "", intro, ""]
    for section in article.sections:
        lines += [f"## {_clean(section.heading)}", ""]
        for paragraph in section.paragraphs:
            lines += [_clean(paragraph), ""]
        if section.bullets:
            lines += [f"- {_clean(b)}" for b in section.bullets] + [""]
    body = "\n".join(lines).rstrip()
    if include_faq and article.faq:
        body += "\n\n" + faq_block(faq_items(article.faq))
    return rebuild_contents(body)


def faq_items(faq: list[FaqItem]) -> list[dict]:
    return [{"question": _clean(f.question), "answer": _clean(f.answer)} for f in faq]


def _split(markdown: str) -> list[tuple[str | None, str]]:
    """[(heading or None for text before the first H2, block text including the heading)]."""
    marks = list(_H2.finditer(markdown))
    if not marks:
        return [(None, markdown)]
    parts = []
    if markdown[: marks[0].start()].strip():
        parts.append((None, markdown[: marks[0].start()]))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(markdown)
        parts.append((m.group(1).strip(), markdown[m.start() : end]))
    return parts


def _join(parts: list[tuple[str | None, str]]) -> str:
    return "\n\n".join(block.strip() for _, block in parts if block.strip()) + "\n"


def rebuild_contents(markdown: str) -> str:
    """Drop any Contents block and rebuild it from the current headings, after the TL;DR and intro."""
    parts = [p for p in _split(markdown) if p[0] != CONTENTS]
    sections = [h for h, _ in parts if h and h not in (TLDR, INTRO)]
    if len(sections) >= MIN_SECTIONS_FOR_CONTENTS:
        toc = "\n".join([f"## {CONTENTS}", "", *(f"- [{h}](#{anchor(h)})" for h in sections)])
        lead = [i + 1 for i, (h, _) in enumerate(parts) if h in (TLDR, INTRO)]
        at = max(lead) if lead else 0
        parts.insert(at, (CONTENTS, toc))
    return _join(parts)


def set_faq(markdown: str, faq: list[dict], *, include: bool) -> str:
    """Remove the FAQ section, then add it back at the end from ``faq`` when ``include``."""
    parts = [p for p in _split(markdown) if p[0] != FAQ]
    if include and faq:
        parts.append((FAQ, faq_block(faq)))
    return rebuild_contents(_join(parts))
