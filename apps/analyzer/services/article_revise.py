"""Edit an article from the owner's instruction, as a proposal the owner keeps or discards.

The Agent chat calls ``propose`` (its ``propose_article_edit`` tool). The rewrite is
stored on the article as ``extras["proposed_edit"]`` and never changes the article
itself; ``decide`` applies exactly that proposal, by its id, only when the owner
keeps it on the article page. A newer proposal replaces an older one, so an old
id can't be applied after the text it was shown with changed.
"""

from __future__ import annotations

import secrets

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, Field

from apps.growth_agent.services.execution.brand import brand_card, brand_facts, display_name
from apps.growth_agent.services.execution.safety import fact_check_text
from apps.growth_agent.services.execution.writer import KNOWLEDGE_CHARS, WRITER_TIER
from core.llm.structured import ask_structured

from ..models import ContentDraft
from . import content_page
from .article_writer import fit_meta

PURPOSE = "content-article-revise"
INSTRUCTION_MAX_CHARS = 1000
ARTICLE_MAX_CHARS = 60_000
MAX_TOKENS = 16_000
TITLE_MAX = 300
META_MAX = 300
EDITABLE = (ContentDraft.Status.READY, ContentDraft.Status.PUBLISHED)


class ReviseError(Exception):
    """Why the edit can't be made, worded for the owner."""


class Revision(BaseModel):
    title: str = Field(description="The article title, changed only if the instruction asks")
    meta_description: str = Field(description="Meta description under 160 characters")
    markdown: str = Field(description="The whole article in Markdown, with the requested change made")
    summary: str = Field(description="One sentence: what you changed")


def article_for(org_id: int, article_id: int) -> ContentDraft | None:
    return ContentDraft.objects.filter(pk=article_id, organization_id=org_id).first()


def _prompt(draft: ContentDraft, instruction: str, knowledge: str) -> str:
    return (
        "Edit this article as the owner asks. Change only what the instruction asks; keep everything else "
        "word for word, including headings, links, lists, tables and the FAQ. Keep it in Markdown. Use only "
        "facts from the brand knowledge or the article itself; never invent prices, numbers, awards, customer "
        "counts, ratings, reviews or claims. To mention the brand, describe what the knowledge says it does.\n\n"
        f"OWNER'S INSTRUCTION:\n{instruction}\n\n"
        f"BRAND KNOWLEDGE:\n{knowledge}\n\n"
        f"TITLE: {draft.title}\nMETA DESCRIPTION: {draft.meta_description}\n\n"
        f"ARTICLE:\n{draft.markdown[:ARTICLE_MAX_CHARS]}"
    )


def propose(draft: ContentDraft, instruction: str) -> dict:
    """Write the edit and store it as the article's pending proposal; returns it."""
    instruction = " ".join(str(instruction or "").split())[:INSTRUCTION_MAX_CHARS]
    if not instruction:
        raise ReviseError("Say what to change in the article.")
    if draft.status not in EDITABLE or not draft.markdown.strip():
        raise ReviseError("This article isn't finished yet, so it can't be edited.")
    org = draft.organization
    knowledge = brand_facts(org, draft.title or draft.topic, KNOWLEDGE_CHARS)
    plan = ask_structured(
        _prompt(draft, instruction, knowledge),
        Revision,
        system=f"You are a careful editor for {display_name(org)}.\n{brand_card(org)}",
        tier=WRITER_TIER,
        max_tokens=MAX_TOKENS,
        temperature=0.3,
        purpose=PURPOSE,
    )
    if plan is None or not plan.markdown.strip():
        raise ReviseError("The edit couldn't be written right now. Try again.")
    verdict = fact_check_text(plan.markdown, display_name(org), knowledge)
    proposal = {
        "id": secrets.token_urlsafe(8),
        "instruction": instruction,
        "summary": plan.summary.strip()[:300],
        "title": (plan.title.strip() or draft.title)[:TITLE_MAX],
        "meta_description": fit_meta(plan.meta_description),
        "markdown": plan.markdown,
        "check_passed": verdict.passed,
        "check_issues": list(verdict.issues),
        "created_at": timezone.now().isoformat(),
    }
    with transaction.atomic():
        locked = ContentDraft.objects.select_for_update().get(pk=draft.pk)
        locked.extras = {**(locked.extras or {}), "proposed_edit": proposal}
        locked.save(update_fields=["extras", "updated_at"])
    return proposal


def pending(draft: ContentDraft) -> dict | None:
    proposal = (draft.extras or {}).get("proposed_edit")
    return proposal if isinstance(proposal, dict) else None


def decide(draft_id: int, org_id: int, proposal_id: str, *, keep: bool) -> ContentDraft:
    """Apply (keep) or drop (discard) the pending proposal named by ``proposal_id``."""
    with transaction.atomic():
        draft = ContentDraft.objects.select_for_update().filter(pk=draft_id, organization_id=org_id).first()
        if draft is None:
            raise LookupError("Article not found.")
        proposal = pending(draft)
        if proposal is None or proposal.get("id") != proposal_id:
            raise ReviseError("That edit is no longer pending. Ask the Agent again.")
        extras = {k: v for k, v in (draft.extras or {}).items() if k != "proposed_edit"}
        draft.extras = extras
        fields = ["extras"]
        if keep:
            draft.title = proposal["title"]
            draft.meta_description = proposal["meta_description"]
            draft.markdown = content_page.rebuild_contents(proposal["markdown"])
            draft.check_passed = proposal["check_passed"]
            draft.check_issues = proposal["check_issues"]
            fields += ["title", "meta_description", "markdown", "check_passed", "check_issues"]
        draft.save(update_fields=[*fields, "updated_at"])
        return draft
