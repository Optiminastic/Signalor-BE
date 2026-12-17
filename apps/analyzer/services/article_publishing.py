"""Send Content articles to the brand's own site: WordPress, Shopify or GitHub.

A send is approved by the click for the exact text at that moment (hashed);
if the article changes before it goes out, the send stops. Drafts are the
default. Live or scheduled sends are refused while the fact check has open
issues. A send that may have reached the site but got no answer is marked
"unknown" and never retried blindly; WordPress is checked for the post first.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import close_old_connections, transaction
from django.utils import timezone

from apps.github_agent.models import GithubInstallation
from apps.integrations.models import Integration
from apps.integrations.services.publish_errors import PublishFailed, PublishUncertain

from ..models import ArticlePublication, ContentDraft

logger = logging.getLogger("apps")

Pub = ArticlePublication
MIN_SCHEDULE_AHEAD = timedelta(minutes=10)
MAX_SCHEDULE_AHEAD = timedelta(days=365)
SLUG_MAX = 80


def content_hash(draft: ContentDraft) -> str:
    text = "\x1f".join([draft.title or "", draft.meta_description or "", draft.markdown or ""])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slug_for(draft: ContentDraft) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (draft.title or draft.topic or "article").lower()).strip("-")
    return base[:SLUG_MAX].rstrip("-") or f"article-{draft.pk}"


def wordpress_for(org) -> Integration | None:
    return _integration(org, Integration.Provider.WORDPRESS)


def shopify_for(org) -> Integration | None:
    return _integration(org, Integration.Provider.SHOPIFY)


def _integration(org, provider) -> Integration | None:
    return (
        Integration.objects.filter(organization=org, provider=provider, is_active=True)
        .order_by("-updated_at")
        .first()
    )


def github_for(org) -> GithubInstallation | None:
    return (
        GithubInstallation.objects.filter(organization=org, is_active=True)
        .exclude(repo_full_name="")
        .order_by("-created_at")
        .first()
    )


def targets(org) -> list[dict]:
    """Every platform, whether it's connected, and what it can do (no network calls)."""
    wp, shop, gh = wordpress_for(org), shopify_for(org), github_for(org)
    return [
        {
            "platform": "wordpress",
            "label": "WordPress",
            "connected": bool(wp),
            "name": (wp.metadata.get("site_url") or wp.metadata.get("blog_url") or "") if wp else "",
            "can_schedule": True,
        },
        {
            "platform": "shopify",
            "label": "Shopify",
            "connected": bool(shop),
            "name": shop.metadata.get("shop_domain", "") if shop else "",
            "can_schedule": True,
        },
        {
            "platform": "github",
            "label": "GitHub (Next.js)",
            "connected": bool(gh),
            "name": gh.repo_full_name if gh else "",
            "can_schedule": False,
        },
    ]


class RequestError(Exception):
    """A send that can't be started; the message is shown as is."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class SendRequest:
    platform: str
    mode: str
    publish_at: datetime | None


def _check(draft: ContentDraft, req: SendRequest) -> None:
    if draft.status not in (ContentDraft.Status.READY, ContentDraft.Status.PUBLISHED):
        raise RequestError("Only a finished article can be published.", 409)
    if req.platform not in Pub.Platform.values or req.mode not in Pub.Mode.values:
        raise RequestError("Pick a platform and how to publish.")
    target = next(t for t in targets(draft.organization) if t["platform"] == req.platform)
    if not target["connected"]:
        raise RequestError(f"Connect {target['label']} in Integrations first.")
    if req.mode != Pub.Mode.DRAFT and draft.check_passed is False:
        raise RequestError(
            "Fix the issues the check found, or send it as a draft to review on your site.", 409
        )
    if req.mode == Pub.Mode.SCHEDULED:
        _check_schedule(req, target)


def _check_schedule(req: SendRequest, target: dict) -> None:
    if not target["can_schedule"]:
        raise RequestError(f"{target['label']} can't schedule. Send a draft or publish now.")
    now = timezone.now()
    if req.publish_at is None or req.publish_at < now + MIN_SCHEDULE_AHEAD:
        raise RequestError("Pick a time at least 10 minutes from now.")
    if req.publish_at > now + MAX_SCHEDULE_AHEAD:
        raise RequestError("Pick a time within the next year.")


def request_send(draft: ContentDraft, req: SendRequest, email: str) -> tuple[ArticlePublication, bool]:
    """Record the send and start it; returns (publication, created). A send already
    in progress for this article and platform is returned instead of a second one."""
    _check(draft, req)
    in_flight = Pub.objects.filter(
        draft=draft, platform=req.platform, status__in=[Pub.Status.QUEUED, Pub.Status.SENDING]
    )
    if existing := in_flight.first():
        return existing, False
    pub = Pub.objects.create(
        organization_id=draft.organization_id,
        draft=draft,
        platform=req.platform,
        mode=req.mode,
        publish_at=req.publish_at if req.mode == Pub.Mode.SCHEDULED else None,
        content_hash=content_hash(draft),
        slug=slug_for(draft),
        created_by=email,
    )
    start(pub.id)
    return pub, True


def start(pub_id: int) -> threading.Thread:
    thread = threading.Thread(target=_thread, args=(pub_id,), daemon=True, name=f"article-pub-{pub_id}")
    thread.start()
    return thread


def _thread(pub_id: int) -> None:
    close_old_connections()
    try:
        send(pub_id)
    finally:
        close_old_connections()


def send(pub_id: int) -> None:
    """Claim the queued publication and send it once."""
    with transaction.atomic():
        claimed = Pub.objects.filter(pk=pub_id, status=Pub.Status.QUEUED).update(status=Pub.Status.SENDING)
    if not claimed:
        return  # another worker has it, or it already finished
    pub = Pub.objects.select_related("draft", "organization").get(pk=pub_id)
    from .article_senders import deliver  # platform calls live there

    try:
        if content_hash(pub.draft) != pub.content_hash:
            raise PublishFailed(
                "The article changed after you clicked publish. Publish it again to send the new text."
            )
        deliver(pub)
    except PublishUncertain as exc:
        _finish(pub, Pub.Status.UNKNOWN, str(exc))
    except PublishFailed as exc:
        _finish(pub, Pub.Status.FAILED, str(exc))
    except Exception:  # noqa: BLE001 - a send must always end in a stored state
        logger.exception("article publication %s failed", pub_id)
        _finish(pub, Pub.Status.FAILED, "Publishing failed unexpectedly. Try again.")


def _finish(pub: ArticlePublication, status: str, error: str) -> None:
    pub.status, pub.error = status, error[:1000]
    pub.save(update_fields=["status", "error", "updated_at"])


def mark_done(
    pub: ArticlePublication, *, external_id: str, url: str, edit_url: str, container_id: str = ""
) -> None:
    pub.status, pub.error = Pub.Status.DONE, ""
    pub.external_id, pub.url, pub.edit_url = external_id[:120], url[:500], edit_url[:500]
    pub.container_id = container_id[:120]
    pub.save()
    if pub.mode == Pub.Mode.LIVE and url:
        draft = pub.draft
        draft.status, draft.published_url, draft.published_at = (
            ContentDraft.Status.PUBLISHED,
            url[:500],
            timezone.now(),
        )
        draft.save(update_fields=["status", "published_url", "published_at", "updated_at"])


def previous(pub: ArticlePublication) -> ArticlePublication | None:
    """The last successful send of this article to the same platform, to update rather than duplicate."""
    return (
        Pub.objects.filter(draft_id=pub.draft_id, platform=pub.platform, status=Pub.Status.DONE)
        .exclude(pk=pub.pk)
        .exclude(external_id="")
        .order_by("-created_at", "-id")
        .first()
    )
