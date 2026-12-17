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
from core.llm.client import OUT_OF_CREDIT, account_problem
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


def _unsupported(issues) -> str:
    items = [" ".join(str(i).split())[:300] for i in (issues or []) if str(i).strip()]
    return "\n".join(f"- {i}" for i in items[:12])


def _prompt(draft: ContentDraft, instruction: str, knowledge: str, flagged: str = "") -> str:
    cleanup = (
        "CLAIMS THE FACT CHECK COULD NOT BACK UP (remove each one, or rewrite the sentence without the "
        f"unsupported detail, even if the owner didn't ask):\n{flagged}\n\n"
        if flagged
        else ""
    )
    return (
        "Edit this article as the owner asks. Keep everything else word for word, including headings, links, "
        "lists, tables and the FAQ, except brand claims the knowledge doesn't support: remove those. Keep it in "
        "Markdown. Use only facts from the brand knowledge; never keep or add prices, numbers, customer counts, "
        "ratings, reviews, testimonials, locations, delivery times, payment terms, policies, deadlines or awards "
        "the knowledge doesn't state. To mention the brand, describe what the knowledge says it does.\n\n"
        f"OWNER'S INSTRUCTION:\n{instruction}\n\n"
        f"{cleanup}"
        f"BRAND KNOWLEDGE:\n{knowledge}\n\n"
        f"TITLE: {draft.title}\nMETA DESCRIPTION: {draft.meta_description}\n\n"
        f"ARTICLE:\n{draft.markdown[:ARTICLE_MAX_CHARS]}"
    )


def _unavailable() -> str:
    """Why no edit came back: the AI account's refusal when there was one, else a plain retry."""
    status = account_problem()
    if status == OUT_OF_CREDIT:
        return (
            "The AI service is out of credit, so no edit was written. Nothing is wrong with the request: "
            "add credit to the AI account, then ask again."
        )
    if status:
        return (
            "The AI service refused the request (account problem), so no edit was written. Ask again later."
        )
    return "The edit couldn't be written right now. Try again."


def _write(draft: ContentDraft, prompt: str) -> Revision:
    org = draft.organization
    plan = ask_structured(
        prompt,
        Revision,
        system=f"You are a careful editor for {display_name(org)}.\n{brand_card(org)}",
        tier=WRITER_TIER,
        max_tokens=MAX_TOKENS,
        temperature=0.3,
        purpose=PURPOSE,
    )
    if plan is None or not plan.markdown.strip():
        raise ReviseError(_unavailable())
    return plan


def _checked_edit(draft: ContentDraft, instruction: str, knowledge: str):
    """Write the edit; if the fact check flags claims, rewrite once without them and check again."""
    name = display_name(draft.organization)
    plan = _write(draft, _prompt(draft, instruction, knowledge, _unsupported(draft.check_issues)))
    verdict = fact_check_text(plan.markdown, name, knowledge)
    if verdict.passed or not verdict.issues:
        return plan, verdict
    retry = ContentDraft(
        organization=draft.organization,
        title=plan.title or draft.title,
        meta_description=plan.meta_description,
        markdown=plan.markdown,
    )
    plan2 = _write(
        retry, _prompt(retry, "Only remove the flagged claims.", knowledge, _unsupported(verdict.issues))
    )
    verdict2 = fact_check_text(plan2.markdown, name, knowledge)
    plan2.summary = f"{plan.summary.strip()} Removed claims your brand facts don't back up."
    return plan2, verdict2


def propose(draft: ContentDraft, instruction: str) -> dict:
    """Write the edit and store it as the article's pending proposal; returns it."""
    instruction = " ".join(str(instruction or "").split())[:INSTRUCTION_MAX_CHARS]
    if not instruction:
        raise ReviseError("Say what to change in the article.")
    if draft.status not in EDITABLE or not draft.markdown.strip():
        raise ReviseError("This article isn't finished yet, so it can't be edited.")
    knowledge = brand_facts(draft.organization, draft.title or draft.topic, KNOWLEDGE_CHARS)
    plan, verdict = _checked_edit(draft, instruction, knowledge)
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
