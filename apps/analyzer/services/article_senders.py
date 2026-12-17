"""The platform half of publishing: turn an article into a post on WordPress, Shopify or GitHub
(Webflow, Wix, HubSpot and Ghost are in article_senders_blogs).

Called by article_publishing.send with a claimed publication. Raises
PublishFailed (nothing created) or PublishUncertain (may have been created).
"""

from __future__ import annotations

import html
import logging

import requests

from apps.integrations.github.client import GithubClient
from apps.integrations.services import shopify_articles, wordpress_posts
from apps.integrations.services.publish_errors import PublishFailed, PublishUncertain

from ..models import ArticlePublication
from ..url_guard import SSRFValidationError, guarded_session, validate_public_url
from .article_github import RepoPage, open_page
from .article_html import markdown_to_html
from .article_publishing import github_for, mark_done, previous, shopify_for, wordpress_for

logger = logging.getLogger("apps")
Pub = ArticlePublication
LIVE_CHECK_TIMEOUT = 10


def deliver(pub: ArticlePublication) -> None:
    from .article_senders_blogs import SENDERS  # Webflow, Wix, HubSpot, Ghost

    own = {"wordpress": _wordpress, "shopify": _shopify, "github": _github}
    {**own, **SENDERS}[pub.platform](pub)


def _wordpress(pub: ArticlePublication) -> None:
    integration = wordpress_for(pub.organization)
    if integration is None:
        raise PublishFailed("WordPress isn't connected any more. Reconnect it in Integrations.")
    draft = pub.draft
    post = wordpress_posts.WordPressPost(
        title=draft.title,
        html=markdown_to_html(draft.markdown),
        excerpt=draft.meta_description,
        slug=pub.slug,
        mode=pub.mode,
        publish_at=pub.publish_at,
    )
    before = previous(pub)
    try:
        saved = wordpress_posts.save_post(integration, post, before.external_id if before else "")
    except PublishUncertain:
        saved = wordpress_posts.find_post(integration, pub.slug)  # did it arrive after all?
        if saved is None:
            raise
    mark_done(pub, external_id=saved.post_id, url=saved.url, edit_url=saved.edit_url)


def _shopify(pub: ArticlePublication) -> None:
    integration = shopify_for(pub.organization)
    if integration is None:
        raise PublishFailed("Shopify isn't connected any more. Reconnect it in Integrations.")
    draft = pub.draft
    article = shopify_articles.ShopifyArticle(
        title=draft.title,
        html=markdown_to_html(draft.markdown),
        summary=draft.meta_description,
        handle=pub.slug,
        mode=pub.mode,
        publish_at=pub.publish_at,
    )
    before = previous(pub)
    existing = (
        shopify_articles.SavedArticle(before.external_id, before.container_id, before.url, before.edit_url)
        if before and before.container_id
        else None
    )
    saved = shopify_articles.save_article(integration, article, existing)
    mark_done(
        pub, external_id=saved.article_id, url=saved.url, edit_url=saved.edit_url, container_id=saved.blog_id
    )


def _github(pub: ArticlePublication) -> None:
    installation = github_for(pub.organization)
    if installation is None:
        raise PublishFailed("The Signalor GitHub app isn't connected any more. Reconnect it in Integrations.")
    before = previous(pub)
    if before and before.mode == Pub.Mode.DRAFT and pub.mode == Pub.Mode.LIVE:
        _merge_open(pub, installation, before)
        return
    draft = pub.draft
    page = RepoPage(
        draft.title, draft.meta_description, draft.markdown, pub.slug, merge=pub.mode == Pub.Mode.LIVE
    )
    opened = open_page(installation, page)
    mark_done(pub, external_id=opened.number, url=opened.url, edit_url=opened.url)


def _merge_open(pub: ArticlePublication, installation, before: ArticlePublication) -> None:
    """Going live after a draft: merge the pull request the draft opened."""
    client = GithubClient(installation.installation_id, installation.repo_full_name)
    try:
        client.merge_pull_request(int(before.external_id), f"Add article: {pub.draft.title}")
    except (ValueError, TypeError) as exc:
        raise PublishFailed(
            "Couldn't merge the pull request from the draft. It may be closed or need changes; check it on GitHub."
        ) from exc
    mark_done(pub, external_id=before.external_id, url=before.url, edit_url=before.edit_url)


def check_live(pub: ArticlePublication) -> bool:
    """True when the published address loads (redirects followed safely); stored on the row."""
    from django.utils import timezone

    ok = False
    if pub.url and pub.platform != Pub.Platform.GITHUB:
        try:
            validate_public_url(pub.url)
            resp = guarded_session().get(pub.url, timeout=LIVE_CHECK_TIMEOUT, allow_redirects=True)
            title = (pub.draft.title or "")[:40].lower()
            page = resp.text.lower()
            ok = resp.status_code < 400 and (title in page or html.escape(title) in page)
        except (SSRFValidationError, requests.RequestException):
            ok = False
    pub.live_ok, pub.checked_at = ok, timezone.now()
    pub.save(update_fields=["live_ok", "checked_at", "updated_at"])
    return ok
