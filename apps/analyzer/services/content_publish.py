"""Send a finished Content Studio page to the brand's own CMS, as a draft for a person to publish.

Only WordPress today. The page is never made live from here: it lands as a draft post
so the brand reviews it in its own admin first.
"""

from __future__ import annotations

import logging

from apps.integrations.models import Integration
from apps.integrations.services.wordpress import publish_wordpress_post

from ..models import ContentDraft
from .content_html import draft_html
from .content_page import anchor

logger = logging.getLogger(__name__)

SLUG_MAX = 80
NO_SITE = "Connect WordPress to send pages to your site."


class PushError(Exception):
    """The page could not be sent; ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


def _wordpress_for(draft: ContentDraft) -> Integration:
    integration = Integration.objects.filter(
        organization_id=draft.organization_id, provider=Integration.Provider.WORDPRESS, is_active=True
    ).first()
    if integration is None:
        raise PushError(NO_SITE, 409)
    return integration


def _edit_url(integration: Integration, result: dict) -> str:
    """The WordPress edit screen for the new post, or its address when the site is not self-hosted."""
    post_id = result.get("id") or 0
    site = ((integration.metadata or {}).get("site_url") or "").rstrip("/")
    if post_id and site:
        return f"{site}/wp-admin/post.php?post={int(post_id)}&action=edit"
    return str(result.get("url") or "")


def push_to_wordpress(draft: ContentDraft) -> str:
    """Create the page as a WordPress draft post; the edit address, saved on the draft."""
    if draft.status not in (ContentDraft.Status.READY, ContentDraft.Status.PUBLISHED):
        raise PushError("Only a finished page can be sent to WordPress.", 409)
    integration = _wordpress_for(draft)
    title = draft.title or draft.topic
    try:
        result = publish_wordpress_post(
            integration,
            title=title,
            content=draft_html(draft.markdown),
            excerpt=draft.meta_description,
            status="draft",
            slug=anchor(title)[:SLUG_MAX],
        )
    except ValueError as exc:
        raise PushError(str(exc), 502) from exc
    except Exception as exc:
        logger.exception("Content draft push to WordPress failed.")
        raise PushError("WordPress did not accept the page. Try again in a moment.", 502) from exc
    draft.cms_edit_url = _edit_url(integration, result)[:500]
    draft.save(update_fields=["cms_edit_url", "updated_at"])
    return draft.cms_edit_url
