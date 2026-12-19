"""Agent tools for "Edit with Agent": read an attached Content Studio article and propose an edit.

Both take the article id and only find articles of the program's own brand. The edit
is a proposal stored on the article; the owner keeps or discards it on the article
page, so the Agent never changes the article itself.
"""

from __future__ import annotations

from ...models import GrowthProgram
from ..agent.results import Failure, ToolResult

PREVIEW_CHARS = 12_000


def _article(program: GrowthProgram, args: dict):
    from apps.analyzer.services import article_revise

    try:
        article_id = int(args.get("article_id"))
    except (TypeError, ValueError):
        return None, ToolResult.fail(
            Failure.INVALID, "article_id must be a number.", "Use the attached article's id."
        )
    draft = article_revise.article_for(program.organization_id, article_id)
    if draft is None:
        return None, ToolResult.fail(
            Failure.NOT_FOUND, "No such article for this brand.", "Use the attached article's id."
        )
    return draft, None


def get_article(program: GrowthProgram, args: dict) -> dict | ToolResult:
    draft, failure = _article(program, args)
    if failure:
        return failure
    return {
        "id": draft.id,
        "title": draft.title,
        "status": draft.status,
        "meta_description": draft.meta_description,
        "keyword": draft.keyword,
        "markdown": draft.markdown[:PREVIEW_CHARS],
        "truncated": len(draft.markdown) > PREVIEW_CHARS,
        "review_notes": draft.check_issues,
    }


def propose_article_edit(program: GrowthProgram, args: dict) -> dict | ToolResult:
    from apps.analyzer.services import article_revise

    draft, failure = _article(program, args)
    if failure:
        return failure
    try:
        proposal = article_revise.propose(draft, str(args.get("instruction") or ""))
    except article_revise.ReviseError as exc:
        return ToolResult.fail(Failure.INVALID, str(exc), "Tell the owner why.")
    return {
        "article_id": draft.id,
        "summary": proposal["summary"],
        "fact_check_passed": proposal["check_passed"],
        "fact_check_issues": proposal["check_issues"],
        "next_step": "Tell the owner the edit is ready to keep or discard on the article page; it is not applied yet.",
    }
