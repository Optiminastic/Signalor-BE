"""The platform half of publishing for blogs connected with the owner's own key:
Webflow, Wix, HubSpot and Ghost, and the owner's own webhook.

Same contract as article_senders: called with a claimed publication, raises
PublishFailed (nothing new made) or PublishUncertain (a post may exist). A create
that got no answer is looked up on the site before giving up, and a post id is
remembered as soon as it exists, so a later failed step never leads to a duplicate.
"""

from __future__ import annotations

from django.utils import timezone

from apps.integrations.services import article_webhook, ghost_admin, hubspot_blog, webflow_cms, wix_blog
from apps.integrations.services.publish_errors import PublishFailed, PublishUncertain

from ..models import ArticlePublication
from ..url_guard import SSRFValidationError, guarded_session, validate_public_url
from .article_html import markdown_to_html
from .article_publishing import keyed_for, mark_done, previous, remember

Pub = ArticlePublication
NOT_CONNECTED = "{label} isn't connected any more. Connect it again from the publish window."


def _account(pub: ArticlePublication, label: str):
    found = keyed_for(pub.organization, pub.platform)
    if found is None:
        raise PublishFailed(NOT_CONNECTED.format(label=label))
    return found, found.get_access_token(), found.metadata


def _parts(pub: ArticlePublication) -> tuple[str, str, str]:
    draft = pub.draft
    return draft.title, markdown_to_html(draft.markdown), draft.meta_description


def webflow(pub: ArticlePublication) -> None:
    _, token, meta = _account(pub, "Webflow")
    target = webflow_cms.Collection(
        **{k: str(meta.get(k, "")) for k in webflow_cms.Collection.__dataclass_fields__}
    )
    title, html, summary = _parts(pub)
    item = webflow_cms.Item(title, pub.slug, html, summary)
    before = previous(pub)
    item_id = before.external_id if before else ""
    try:
        item_id = webflow_cms.save(token, target, item, item_id)
    except PublishUncertain:
        if item_id or not (item_id := webflow_cms.find(token, target, pub.slug)):
            raise
    remember(pub, external_id=item_id)
    live = pub.mode == Pub.Mode.LIVE
    if live:
        webflow_cms.publish(token, target, item_id)
    mark_done(
        pub, external_id=item_id, url=webflow_cms.page_url(target, pub.slug) if live else "", edit_url=""
    )


def wix(pub: ArticlePublication) -> None:
    _, key, meta = _account(pub, "Wix")
    site = wix_blog.Site(key, str(meta.get("site_id", "")), str(meta.get("member_id", "")))
    title, html, excerpt = _parts(pub)
    post = wix_blog.Post(title, pub.slug, html, excerpt)
    live = pub.mode == Pub.Mode.LIVE
    before = previous(pub)
    if before:
        saved = wix_blog.update(site, before.external_id, post, live)
    else:
        try:
            saved = wix_blog.create(site, post, live)
        except PublishUncertain:
            if not (saved := wix_blog.find(site, title)):
                raise
    post_id = str(saved.get("id") or (before.external_id if before else ""))
    remember(pub, external_id=post_id)
    url = wix_blog.page_url(saved) if live else ""
    mark_done(pub, external_id=post_id, url=url, edit_url=wix_blog.dashboard_url(site))


def _hubspot_saved(pub: ArticlePublication, token: str, blog_id: str, post) -> tuple[dict, bool]:
    """(HubSpot's post, whether it was already live before this send)."""
    before = previous(pub)
    if before:
        live_now = hubspot_blog.is_live(hubspot_blog.get(token, before.external_id))
        if live_now and pub.mode == Pub.Mode.SCHEDULED:
            raise PublishFailed(
                "This post is already live on HubSpot. Send it live to update it, or as a draft."
            )
        saved = hubspot_blog.update(token, before.external_id, post, live_now)
        return {**saved, "id": saved.get("id") or before.external_id}, live_now
    try:
        saved = hubspot_blog.create(token, blog_id, post)
    except PublishUncertain:
        if not (saved := hubspot_blog.find(token, blog_id, pub.slug)):
            raise
    return saved, False


def hubspot(pub: ArticlePublication) -> None:
    _, token, meta = _account(pub, "HubSpot")
    blog_id = str(meta.get("blog_id", ""))
    title, html, summary = _parts(pub)
    saved, live_now = _hubspot_saved(pub, token, blog_id, hubspot_blog.Post(title, pub.slug, html, summary))
    post_id = str(saved.get("id") or "")
    remember(pub, external_id=post_id, container_id=blog_id)
    if pub.mode == Pub.Mode.LIVE:
        hubspot_blog.go_live(token, post_id, blog_id, live_now)
    elif pub.mode == Pub.Mode.SCHEDULED and pub.publish_at:
        hubspot_blog.schedule(token, post_id, pub.publish_at)
    url = str(saved.get("url") or "") if pub.mode != Pub.Mode.DRAFT else ""
    mark_done(pub, external_id=post_id, url=url, edit_url="", container_id=blog_id)


def ghost_site(admin_url: str, key: str) -> ghost_admin.Site:
    """The owner's Ghost site, its address checked public and every request guarded."""
    url = ghost_admin.clean_url(admin_url)
    try:
        validate_public_url(url)
    except SSRFValidationError as exc:
        raise PublishFailed("That address isn't a public website.") from exc
    return ghost_admin.Site(url, key, guarded_session())


def ghost(pub: ArticlePublication) -> None:
    _, key, meta = _account(pub, "Ghost")
    site = ghost_site(str(meta.get("admin_url", "")), key)
    title, html, excerpt = _parts(pub)
    post = ghost_admin.Post(title, pub.slug, html, excerpt)
    before = previous(pub)
    if before:
        saved = ghost_admin.update(site, before.external_id, post, pub.mode, pub.publish_at)
    else:
        try:
            saved = ghost_admin.create(site, post, pub.mode, pub.publish_at)
        except PublishUncertain:
            if not (saved := ghost_admin.find(site, pub.slug)):
                raise
    post_id = str(saved.get("id") or "")
    remember(pub, external_id=post_id)
    url = str(saved.get("url") or "") if pub.mode != Pub.Mode.DRAFT else ""
    mark_done(pub, external_id=post_id, url=url, edit_url=ghost_admin.edit_url(site, post_id))


def public_http(url: str):
    """A guarded session for the owner's own address, after checking it's public https."""
    if not url.startswith("https://"):
        raise PublishFailed("Use an https:// address.")
    try:
        validate_public_url(url)
    except SSRFValidationError as exc:
        raise PublishFailed("That address isn't a public website.") from exc
    return guarded_session()


def webhook_payload(pub: ArticlePublication) -> dict:
    draft, before = pub.draft, previous(pub)
    return {
        "event": "article.publish",
        "delivery_id": pub.pk,
        "article_id": draft.pk,
        "previous_id": before.external_id if before else "",
        "mode": pub.mode,
        "title": draft.title,
        "slug": pub.slug,
        "meta_description": draft.meta_description,
        "language": draft.language,
        "html": markdown_to_html(draft.markdown),
        "markdown": draft.markdown,
        "sent_at": timezone.now().isoformat(),
    }


def webhook(pub: ArticlePublication) -> None:
    _, secret, meta = _account(pub, "Your webhook")
    url = str(meta.get("url", ""))
    answer = article_webhook.post(public_http(url), url, secret, webhook_payload(pub))
    external = str(answer.get("id") or f"signalor-{pub.draft_id}")[:120]
    live_url = str(answer.get("url") or "") if pub.mode == Pub.Mode.LIVE else ""
    if not live_url.startswith("https://"):
        live_url = ""  # only a real web address is shown and checked
    edit = str(answer.get("edit_url") or "")
    mark_done(pub, external_id=external, url=live_url, edit_url=edit if edit.startswith("https://") else "")


SENDERS = {"webflow": webflow, "wix": wix, "hubspot": hubspot, "ghost": ghost, "webhook": webhook}
