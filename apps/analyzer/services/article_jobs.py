"""Runs an article written from a template (or its translation) and stores the result.

Called from content_drafts.generate_draft, which keeps writing plain Content page
drafts exactly as before; only drafts with settings or a source article land here.
"""

from __future__ import annotations

import logging

from apps.growth_agent.services.execution.brand import display_name

from ..models import ContentDraft
from .article_render import LINK, links_in, normalize_url
from .article_settings import parse_settings
from .article_writer import Written, check_issues, translate, write
from .content_page import faq_items, funnel_split, intro_issue

logger = logging.getLogger("apps")


def generate(draft: ContentDraft) -> None:
    if draft.translation_of_id:
        _translation(draft)
        return
    written = write(draft)
    if written is None:
        _fail(draft, "The writer returned nothing. Try again.")
        return
    _store(draft, written)
    start_translations(draft)


def _store(draft: ContentDraft, written: Written) -> None:
    from .content_drafts import _set_keyword  # the module that calls this one

    article, s = written.article, parse_settings(draft.settings)
    issues = check_issues(article, written.markdown, display_name(draft.organization), written.knowledge)
    if problem := intro_issue(article.introduction):
        issues.append(problem)
    draft.title = article.title[:300]
    draft.meta_description = article.meta_description[:300]
    draft.include_faq = s.structure.faqs
    draft.faq = faq_items(article.faq) if s.structure.faqs else []
    draft.markdown = written.markdown
    draft.check_passed = not issues
    draft.check_issues = issues
    draft.funnel = funnel_split(article.funnel)
    draft.extras = written.extras
    _set_keyword(draft, article.primary_keyword)
    draft.status = ContentDraft.Status.READY
    draft.error = ""
    draft.save()


def start_translations(source: ContentDraft) -> list[ContentDraft]:
    """One new draft per language the settings ask for, each translated in the background."""
    from .content_drafts import start_generation

    s = parse_settings(source.settings)
    created = []
    for language in s.translate.languages:
        if language == s.content.language:
            continue
        settings = s.model_copy(deep=True)
        settings.content.language = language
        settings.translate.languages = []
        created.append(
            ContentDraft.objects.create(
                organization_id=source.organization_id,
                analysis_run_id=source.analysis_run_id,
                template_id=source.template_id,
                topic=source.topic,
                created_by=source.created_by,
                settings=settings.model_dump(),
                language=language,
                translation_of=source,
            )
        )
    for draft in created:
        start_generation(draft.id)
    return created


def _translation(draft: ContentDraft) -> None:
    source = draft.translation_of
    if source is None or source.status != ContentDraft.Status.READY:
        _fail(draft, "The original article isn't ready, so it can't be translated yet.")
        return
    result = translate(source, draft.language)
    if result is None:
        _fail(draft, "The translation came back empty. Try again.")
        return
    allowed = {normalize_url(u) for u in links_in(source.markdown)}
    draft.markdown = LINK.sub(
        lambda m: m.group(0) if normalize_url(m.group(2)) in allowed else m.group(1), result.markdown
    )
    draft.title = result.title[:300]
    draft.meta_description = result.meta_description[:300]
    draft.keyword = " ".join(result.keyword.split())[:200]
    draft.funnel = source.funnel
    draft.include_faq, draft.faq = source.include_faq, []
    draft.extras = {**(source.extras or {}), "word_count": len(draft.markdown.split())}
    # Same facts as the checked original; a translation adds none.
    draft.check_passed, draft.check_issues = source.check_passed, []
    draft.status, draft.error = ContentDraft.Status.READY, ""
    draft.save()


def _fail(draft: ContentDraft, message: str) -> None:
    draft.status = ContentDraft.Status.FAILED
    draft.error = message
    draft.save(update_fields=["status", "error", "updated_at"])
