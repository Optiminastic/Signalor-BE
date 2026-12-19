"""Create, update and find WordPress posts for Content articles (self-hosted and .com).

Separate from ``wordpress.publish_wordpress_post`` (used by the Growth Agent) so
that errors say whether a post may have been created (see publish_errors).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urljoin

import requests

from .publish_errors import PublishFailed, refused, send
from .wordpress import WPCOM_API_BASE, _auth_header, _is_wpcom, _normalize_site_url, _wpcom_auth_header

STATUSES = {"draft": "draft", "live": "publish", "scheduled": "future"}


@dataclass(frozen=True)
class WordPressPost:
    title: str
    html: str
    excerpt: str
    slug: str
    mode: str  # draft | live | scheduled
    publish_at: datetime | None = None


@dataclass(frozen=True)
class SavedPost:
    post_id: str
    url: str
    edit_url: str
    status: str


def _site(integration) -> str:
    return _normalize_site_url(integration.metadata.get("site_url", ""))


def _payload(post: WordPressPost) -> dict:
    body = {
        "title": post.title.strip(),
        "content": post.html,
        "excerpt": post.excerpt.strip(),
        "status": STATUSES[post.mode],
        "slug": post.slug,
    }
    if post.mode == "scheduled" and post.publish_at:
        stamp = post.publish_at.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
        body["date_gmt"] = stamp
    return body


def save_post(integration, post: WordPressPost, post_id: str = "") -> SavedPost:
    """Create the post, or update ``post_id`` when given. Raises PublishFailed / PublishUncertain."""
    if _is_wpcom(integration):
        return _save_wpcom(integration, post, post_id)
    headers = {**_auth_header(integration.metadata.get("username", ""), integration.get_access_token())}
    url = urljoin(_site(integration) + "/", f"wp-json/wp/v2/posts{'/' + post_id if post_id else ''}")
    resp = send(requests.post, url, headers=headers, json=_payload(post))
    if resp.status_code not in (200, 201):
        raise refused("WordPress", resp)
    data = resp.json()
    pid = str(data.get("id") or "")
    edit = urljoin(_site(integration) + "/", f"wp-admin/post.php?post={pid}&action=edit")
    return SavedPost(pid, data.get("link") or "", edit, str(data.get("status") or ""))


def _save_wpcom(integration, post: WordPressPost, post_id: str) -> SavedPost:
    blog = integration.metadata.get("blog_id", "")
    path = f"{post_id}" if post_id else "new"
    body = _payload(post)
    if "date_gmt" in body:
        body["date"] = body.pop("date_gmt") + "+00:00"
    resp = send(
        requests.post,
        f"{WPCOM_API_BASE}/sites/{blog}/posts/{path}",
        headers=_wpcom_auth_header(integration.get_access_token()),
        json=body,
    )
    if resp.status_code not in (200, 201):
        raise refused("WordPress.com", resp)
    data = resp.json()
    pid = str(data.get("ID") or "")
    edit = f"https://wordpress.com/post/{blog}/{pid}"
    return SavedPost(pid, data.get("URL") or "", edit, str(data.get("status") or ""))


def find_post(integration, slug: str) -> SavedPost | None:
    """The post with this slug in any status (self-hosted only), to settle an uncertain send."""
    if _is_wpcom(integration) or not slug:
        return None
    headers = _auth_header(integration.metadata.get("username", ""), integration.get_access_token())
    url = urljoin(_site(integration) + "/", "wp-json/wp/v2/posts")
    params = {"slug": slug, "status": "any", "context": "edit"}
    try:
        resp = send(requests.get, url, headers=headers, params=params, timeout=15)
    except PublishFailed:
        return None
    if resp.status_code != 200 or not isinstance(resp.json(), list) or not resp.json():
        return None
    data = resp.json()[0]
    pid = str(data.get("id") or "")
    edit = urljoin(_site(integration) + "/", f"wp-admin/post.php?post={pid}&action=edit")
    return SavedPost(pid, data.get("link") or "", edit, str(data.get("status") or ""))
