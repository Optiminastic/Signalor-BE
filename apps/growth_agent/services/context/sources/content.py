"""Content: articles in Content Studio, topics still to write, and audited pages."""

from __future__ import annotations

from collections import Counter

from apps.analyzer.models import ContentDraft, ContentGap, ContentPageAudit

from ..scope import BrandScope, Query


def _drafts(scope: BrandScope, focus: str = ""):
    drafts = ContentDraft.objects.filter(organization=scope.organization)
    if focus:
        drafts = drafts.filter(title__icontains=focus) | drafts.filter(topic__icontains=focus)
    return drafts.order_by("-updated_at")


def _open_gaps(scope: BrandScope):
    return ContentGap.objects.filter(organization=scope.organization, status=ContentGap.Status.OPEN).order_by(
        "-created_at"
    )


def _draft_row(draft: ContentDraft) -> dict:
    return {
        "article_id": draft.id,
        "title": draft.title or draft.topic,
        "status": draft.status,
        "keyword": draft.keyword,
        "monthly_searches": draft.search_volume,
        "scheduled_for": draft.scheduled_for.isoformat() if draft.scheduled_for else None,
        "published_url": draft.published_url or None,
        "prompts_answered": draft.prompts_answered,
    }


def _gap_row(gap: ContentGap) -> dict:
    prompts = gap.prompts if isinstance(gap.prompts, list) else []
    return {"topic": gap.topic, "prompts_it_would_answer": len(prompts)}


def summary(scope: BrandScope) -> dict:
    by_status = Counter(_drafts(scope).values_list("status", flat=True))
    return {
        "articles_by_status": dict(by_status),
        "topics_to_write": _open_gaps(scope).count(),
        "pages_audited": ContentPageAudit.objects.filter(organization=scope.organization).count(),
    }


def detail(scope: BrandScope, query: Query) -> dict:
    audits = ContentPageAudit.objects.filter(organization=scope.organization).order_by("score")
    return {
        "articles": [_draft_row(draft) for draft in _drafts(scope, query.focus)[: query.limit]],
        "topics_to_write": [_gap_row(gap) for gap in _open_gaps(scope)[: query.limit]],
        "lowest_scoring_pages": [{"url": a.url, "score": a.score} for a in audits[: query.limit]],
    }
