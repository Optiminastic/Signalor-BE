"""Writes a page draft for a brand topic, for the Content page.

Reuses the growth agent's writer: brand facts come only from the approved brand
profile and the brand's own knowledge base, and the same text goes to the fact
check. The draft is stored even when the check fails, with the issues, because
it is for a person to review, never published from here.
"""

from __future__ import annotations

import logging
import threading

from django.db import close_old_connections
from pydantic import BaseModel, Field

from apps.growth_agent.services.execution.brand import (
    brand_card,
    brand_facts,
    display_name,
    latest_complete_run,
)
from apps.growth_agent.services.execution.safety import check_article
from apps.growth_agent.services.execution.writer import (
    KNOWLEDGE_CHARS,
    WRITER_MAX_TOKENS,
    WRITER_TIER,
    build_topic_prompt,
)
from core.llm import usage
from core.llm.structured import ask_structured

from ..models import ContentDraft, UserAction
from .content_page import PageDraft, faq_items, funnel_split, intro_issue, render_page

logger = logging.getLogger("apps")

PURPOSE = "content-page-draft"
COVERAGE_PURPOSE = "content-draft-coverage"
TOPIC_MAX_CHARS = 500
MAX_DRAFT_PROMPTS = 20


class Coverage(BaseModel):
    answered: list[int] = Field(default_factory=list, description="Indexes of the questions the page answers")


def prompt_list(prompts: list) -> list[dict]:
    """[{text, volume}] highest volume first; older drafts stored plain strings."""
    items = []
    for p in prompts or []:
        if isinstance(p, dict) and p.get("text"):
            items.append({"text": str(p["text"]), "volume": p.get("volume")})
        elif isinstance(p, str) and p:
            items.append({"text": p, "volume": None})
    return sorted(items, key=lambda p: -(p["volume"] or 0))


def _volume(v) -> str:
    return f" ({v:,} searches/mo)" if v else ""


def writer_topic(draft: ContentDraft) -> str:
    """The writer's TOPIC and page rules: prompts to answer (biggest first) and the FAQ choice."""
    lines = [draft.topic]
    prompts = prompt_list(draft.prompts)[:MAX_DRAFT_PROMPTS]
    if prompts:
        lines += [
            "",
            "QUESTIONS THIS PAGE MUST ANSWER (asked by buyers in AI engines, most searched first). "
            "Base the title on the first question and answer the most searched ones first and most fully:",
            *(f"- {p['text']}{_volume(p['volume'])}" for p in prompts),
        ]
    lines += [
        "",
        "PAGE RULES: the 'answer' field is the page's TL;DR: 2 to 3 sentences that answer the main question "
        "on their own.",
        "The 'introduction' comes right after the TL;DR: 40 to 50 words that tell the reader what the page "
        "covers and why it matters to them, in the brand's voice. Don't repeat the TL;DR.",
        (
            f"The 'primary_keyword' is the page's target keyword: '{draft.keyword}'."
            if draft.keyword
            else "The 'primary_keyword' is the one search keyword (2-6 words) this page should rank for, "
            "as a buyer would type it."
        ),
        "The 'funnel' says what share of people searching that keyword are in each buying stage, in percent "
        "adding up to 100: awareness (learning about the topic), evaluation (comparing options or methods), "
        "decision (ready to choose or buy). Judge it from the keyword's wording and intent.",
    ]
    if draft.include_faq:
        lines.append(
            "Write FAQs only for questions the sections don't already answer; never repeat a section."
        )
    else:
        lines.append("Do not write any FAQs; leave the faq list empty.")
    return "\n".join(lines)


def prompts_answered(markdown: str, prompts: list) -> int | None:
    """How many of the prompts the page answers directly, by an independent check; None if unavailable."""
    texts = [p["text"] for p in prompt_list(prompts)]
    if not texts:
        return None
    listed = "\n".join(f"[{i}] {q}" for i, q in enumerate(texts))
    result = ask_structured(
        "Which of these questions does the PAGE answer directly and specifically? "
        "A passing mention doesn't count.\n\n"
        f"QUESTIONS:\n{listed}\n\nPAGE:\n{markdown[:12000]}",
        Coverage,
        tier="medium",
        max_tokens=300,
        purpose=COVERAGE_PURPOSE,
    )
    if result is None:
        return None
    return len({i for i in result.answered if 0 <= i < len(texts)})


def topic_for_action(action: UserAction) -> str:
    """The question a new page should answer, from the action's title and description."""
    topic = action.title.strip()
    if action.description.strip():
        topic = f"{topic}. {action.description.strip()}"
    return topic[:TOPIC_MAX_CHARS]


def _compact(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def drop_name_spacing_issue(issues: list[str], brand_name: str, markdown: str) -> list[str]:
    """The shared check wants the stored name verbatim ("Scrnstudio"); a page that writes it the
    way the brand does ("SCRN Studio") does mention the brand, so that issue doesn't apply."""
    if not brand_name or _compact(brand_name) not in _compact(markdown):
        return issues
    return [i for i in issues if not i.startswith(f"Page never mentions {brand_name}")]


def grounded_knowledge(org, knowledge: str) -> str:
    """The brand's own live homepage and About page first, as the truth, then the other notes.

    Profiles and knowledge bases can be out of date; the site is how the brand describes
    itself today. Writer and fact check get the same text."""
    from .llms_txt import site_pages, site_text  # llms_txt reads pages the same way

    run = latest_complete_run(org)
    own = site_text(run, site_pages(run)) if run else ""
    if not own.strip():
        return knowledge
    return (
        "THE BRAND IN ITS OWN WORDS (its live site; the truth about what it sells and does; where the notes "
        f"below disagree, follow this):\n{own}\n\nOTHER NOTES ABOUT THE BRAND (may be out of date):\n{knowledge}"
    )


def generate_draft(draft_id: int) -> None:
    draft = ContentDraft.objects.select_related("organization", "translation_of").get(pk=draft_id)
    org = draft.organization
    if draft.settings or draft.translation_of_id:
        _generate_article(draft)
        return
    try:
        knowledge = grounded_knowledge(org, brand_facts(org, draft.topic, KNOWLEDGE_CHARS))
        brand_name = display_name(org)
        article = ask_structured(
            build_topic_prompt(writer_topic(draft), brand_name, knowledge),
            PageDraft,
            system=brand_card(org) or None,
            tier=WRITER_TIER,
            max_tokens=WRITER_MAX_TOKENS,
            temperature=0.3,
            purpose=PURPOSE,
        )
        if article is None:
            _fail(draft, "The writer returned nothing. Try again.")
            return
        verdict = check_article(article, brand_name, knowledge)
        draft.title = article.title[:300]
        draft.meta_description = article.meta_description[:300]
        draft.faq = faq_items(article.faq) if draft.include_faq else []
        draft.markdown = render_page(article, include_faq=draft.include_faq)
        issues = drop_name_spacing_issue(list(verdict.issues), brand_name, draft.markdown)
        if problem := intro_issue(article.introduction):
            issues.append(problem)
        # A failed check always carries its reasons, so no reasons left means it passed.
        draft.check_passed = not issues
        draft.check_issues = issues
        draft.funnel = funnel_split(article.funnel)
        _set_keyword(draft, article.primary_keyword)
        draft.prompts_answered = prompts_answered(
            draft.markdown, prompt_list(draft.prompts)[:MAX_DRAFT_PROMPTS]
        )
        draft.status = ContentDraft.Status.READY
        draft.error = ""
        draft.save()
    except Exception:  # noqa: BLE001 - a failed draft must say so, not stay "generating"
        logger.exception("content draft %s failed", draft_id)
        _fail(draft, "Writing the draft failed. Try again.")


def _generate_article(draft: ContentDraft) -> None:
    """An article written from a template, or a translation of one (services.article_jobs)."""
    from . import article_jobs  # it imports helpers from this module

    try:
        article_jobs.generate(draft)
    except Exception:  # noqa: BLE001 - a failed article must say so, not stay "generating"
        logger.exception("article %s failed", draft.pk)
        _fail(draft, "Writing the article failed. Try again.")


def _set_keyword(draft: ContentDraft, primary: str) -> None:
    """Target keyword and its own search volume and difficulty (never the prompts' total)."""
    if not draft.keyword:
        draft.keyword = " ".join(primary.split())[:200]
    if draft.keyword and draft.search_volume is None and draft.keyword_difficulty is None:
        from .content_calendar import keyword_metrics  # the calendar imports this module

        draft.search_volume, draft.keyword_difficulty = keyword_metrics(draft.keyword)


def _fail(draft: ContentDraft, message: str) -> None:
    draft.status = ContentDraft.Status.FAILED
    draft.error = message
    draft.save(update_fields=["status", "error", "updated_at"])


def start_generation(draft_id: int) -> threading.Thread:
    """Write the draft in a daemon thread (same pattern as the GitHub agent)."""
    thread = threading.Thread(target=_run, args=(draft_id,), daemon=True)
    thread.start()
    return thread


def _run(draft_id: int) -> None:
    close_old_connections()
    try:
        owner = ContentDraft.objects.filter(pk=draft_id).values_list("organization__owner_email", flat=True)
        with usage.attributed(owner.first() or "", feature="fixes"):
            generate_draft(draft_id)
    finally:
        close_old_connections()
