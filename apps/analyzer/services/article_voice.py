"""Makes generated articles read like the brand wrote them, not like a stock AI draft.

Three parts: style rules added to the writer's prompt, a checker that finds the tells
readers (and detectors) notice — stock phrases, em-dash habits, every sentence the same
length — and one polish pass that rewrites only the prose when the checker finds them.
The polish may not change facts, headings, links or structure; if it does, the
original is kept. Nothing here promises a detector score: tools disagree and change.
"""

from __future__ import annotations

import logging
import re
import statistics

from core.llm.structured import ask_structured

from .article_render import StudioDraft, links_in

logger = logging.getLogger("apps")

PURPOSE = "content-article-voice"
POLISH_TIER = "strong"
POLISH_MAX_TOKENS = 7000
POLISH_TEMPERATURE = 0.7
MIN_SENTENCES_FOR_RHYTHM = 12
# Below this spread (in words) every sentence is about the same length: a flat, machine rhythm.
FLAT_RHYTHM_STDEV = 5.0
MAX_EM_DASHES_PER_1000_WORDS = 4

# Phrases that mark text as a generic AI draft. Lowercase; matched on word boundaries.
STOCK_PHRASES = (
    "in today's fast-paced world",
    "in today's digital age",
    "in today's world",
    "in the ever-evolving",
    "ever-changing landscape",
    "in the realm of",
    "navigating the",
    "navigate the complexities",
    "delve into",
    "delves into",
    "dive into",
    "deep dive",
    "it's worth noting",
    "it is worth noting",
    "it's important to note",
    "it is important to note",
    "it's essential to",
    "plays a crucial role",
    "plays a vital role",
    "a testament to",
    "game-changer",
    "game changer",
    "unlock the power",
    "unlock the potential",
    "unleash",
    "elevate your",
    "seamlessly",
    "seamless experience",
    "tapestry",
    "embark on",
    "look no further",
    "whether you're a",
    "when it comes to",
    "at the end of the day",
    "in conclusion",
    "to sum up",
    "in summary",
    "ultimately,",
    "furthermore,",
    "moreover,",
    "additionally,",
    "harness the power",
    "robust",
    "cutting-edge",
    "state-of-the-art",
    "a wide range of",
    "a myriad of",
    "plethora",
    "paramount",
    "meticulous",
    "bustling",
    "vibrant",
)
_STOCK_RE = re.compile(
    "|".join(r"(?<!\w)" + re.escape(p) + (r"(?!\w)" if p[-1].isalnum() else "") for p in STOCK_PHRASES),
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")

VOICE_RULES = (
    "WRITE LIKE THE BRAND'S OWN PEOPLE, NOT LIKE A GENERIC AI DRAFT:\n"
    "- Be specific: name the brand's real products, prices, places, timings and customer questions from "
    "KNOWLEDGE and NOTES instead of general statements. A sentence any brand could have written is a weak "
    "sentence.\n"
    "- Mix sentence lengths on purpose: some very short. Some longer ones that carry a full thought with a "
    "reason or an example. Vary paragraph length too; a one-line paragraph is fine.\n"
    "- Use contractions (it's, you'll, we're) and plain words. Say things directly and take a position "
    "where KNOWLEDGE supports it, instead of hedging.\n"
    "- Don't open sections the same way, don't end each section by restating it, and don't default to "
    "groups of three.\n"
    "- Use at most one em dash per section; prefer commas, colons or a new sentence.\n"
    "- Never use these stock phrases: " + "; ".join(f"'{p}'" for p in STOCK_PHRASES[:24]) + ".\n"
    "- Never invent experiences, customers, quotes or numbers to sound human: specifics must come from "
    "KNOWLEDGE and NOTES."
)


def _prose(article: StudioDraft) -> list[str]:
    """Every running-text field the reader sees, in page order."""
    texts = [article.answer, article.introduction]
    for section in article.sections:
        texts += section.paragraphs + section.bullets + ([section.quote] if section.quote else [])
    texts += [article.conclusion, article.cta_paragraph] + [f.answer for f in article.faq]
    return [t for t in texts if t and t.strip()]


def stock_phrases(text: str) -> list[str]:
    """The stock phrases in ``text``, each once, lowercase, in order of appearance."""
    return list(dict.fromkeys(m.group(0).lower() for m in _STOCK_RE.finditer(text)))


def sentence_lengths(text: str) -> list[int]:
    return [len(s.split()) for s in _SENTENCE_END.split(" ".join(text.split())) if s.strip()]


def voice_issues(article: StudioDraft) -> list[str]:
    """What makes this draft read like a stock AI article, as instructions for the polish."""
    text = "\n".join(_prose(article))
    issues = []
    found = stock_phrases(text)
    if found:
        issues.append("Replace these stock phrases with plain, specific wording: " + "; ".join(found) + ".")
    words = max(len(text.split()), 1)
    dashes = text.count("—") + text.count(" – ")
    if dashes * 1000 / words > MAX_EM_DASHES_PER_1000_WORDS:
        issues.append(f"There are {dashes} em dashes; keep at most one per section.")
    lengths = sentence_lengths(text)
    if len(lengths) >= MIN_SENTENCES_FOR_RHYTHM and statistics.pstdev(lengths) < FLAT_RHYTHM_STDEV:
        issues.append(
            "Sentences are all about the same length. Mix in short sentences and a few longer ones."
        )
    return issues


def polish_prompt(article: StudioDraft, issues: list[str], language: str) -> str:
    return (
        f"Edit this {language} article so it reads like the brand's own people wrote it. Fix these problems:\n"
        + "\n".join(f"- {i}" for i in issues)
        + "\n\nRULES FOR THIS EDIT:\n"
        "- Rewrite only the wording of the running text (answer, introduction, paragraphs, bullets, quote, conclusion, "
        "CTA paragraph, FAQ answers).\n"
        "- Keep the title, meta description, primary keyword, funnel, every heading, the FAQ questions, tables, "
        "key takeaways and image briefs exactly as they are, and keep the same sections in the same order.\n"
        "- Keep every fact, number, name and claim; add none. Keep every Markdown link [words](address) "
        "with the same address.\n\n"
        f"{VOICE_RULES}\n\nARTICLE (JSON):\n{article.model_dump_json()}"
    )


def _same_shape(before: StudioDraft, after: StudioDraft) -> bool:
    """The polish kept the structure, headings and links it was told to keep."""
    if [s.heading for s in before.sections] != [s.heading for s in after.sections]:
        return False
    if [f.question for f in before.faq] != [f.question for f in after.faq]:
        return False
    old_links = {u for t in _prose(before) for u in links_in(t)}
    new_links = {u for t in _prose(after) for u in links_in(t)}
    return old_links == new_links


def _keep_fixed(before: StudioDraft, after: StudioDraft) -> StudioDraft:
    """Prose from the polish; everything the polish may not touch from the original."""
    out = after.model_copy(deep=True)
    out.title, out.meta_description = before.title, before.meta_description
    out.primary_keyword, out.funnel = before.primary_keyword, before.funnel
    out.key_takeaways, out.image_briefs = before.key_takeaways, before.image_briefs
    out.cta_heading = before.cta_heading
    for new, old in zip(out.sections, before.sections, strict=True):
        new.table = old.table
    return out


def polish(article: StudioDraft, language: str, system: str | None) -> tuple[StudioDraft, dict]:
    """The article with its voice fixed, plus a note of what was found and whether it changed."""
    issues = voice_issues(article)
    note = {"issues_found": len(issues), "polished": False, "issues_left": len(issues)}
    if not issues:
        return article, note
    after = ask_structured(
        polish_prompt(article, issues, language),
        StudioDraft,
        system=system,
        tier=POLISH_TIER,
        max_tokens=POLISH_MAX_TOKENS,
        temperature=POLISH_TEMPERATURE,
        purpose=PURPOSE,
    )
    if after is None or not _same_shape(article, after):
        logger.info("article voice polish dropped: %s", "no reply" if after is None else "shape changed")
        return article, note
    fixed = _keep_fixed(article, after)
    left = voice_issues(fixed)
    if len(left) > len(issues):
        return article, note
    return fixed, {**note, "polished": True, "issues_left": len(left)}
