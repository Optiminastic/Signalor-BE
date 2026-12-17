"""HubSpot blog posts for Content articles, with the account's own service key.

The key needs the blog scopes (read blog settings, write and publish blog posts).
A post that has never gone live is edited directly; once live, changes go to its
draft copy first, so sending a draft never changes the live page.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import requests

from .publish_errors import PublishFailed, refused, send

BASE = "https://api.hubapi.com/cms/v3"
SUMMARY_MAX = 1000


@dataclass(frozen=True)
class Blog:
    blog_id: str
    name: str
    url: str


@dataclass(frozen=True)
class Post:
    title: str
    slug: str
    html: str
    summary: str


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _ok(resp: requests.Response, *codes: int) -> dict:
    if resp.status_code not in codes:
        raise refused("HubSpot", resp)
    return resp.json() if resp.content else {}


def blogs(token: str) -> list[Blog]:
    resp = send(requests.get, f"{BASE}/blog-settings/settings", headers=_headers(token), timeout=20)
    found = [
        Blog(str(b.get("id")), str(b.get("name") or b.get("slug") or "Blog"), str(b.get("absoluteUrl") or ""))
        for b in _ok(resp, 200).get("results") or []
    ]
    if not found:
        raise PublishFailed("This HubSpot account has no blog. Create one in HubSpot first.")
    return found


def _fields(post: Post) -> dict:
    summary = post.summary.strip()
    return {
        "name": post.title.strip(),
        "htmlTitle": post.title.strip(),
        "slug": post.slug,
        "postBody": post.html,
        "postSummary": summary[:SUMMARY_MAX],
        "metaDescription": summary[:SUMMARY_MAX],
    }


def create(token: str, blog_id: str, post: Post) -> dict:
    """A new draft post; returns HubSpot's post (id, url, state)."""
    body = {**_fields(post), "contentGroupId": blog_id, "state": "DRAFT"}
    return _ok(send(requests.post, f"{BASE}/blogs/posts", headers=_headers(token), json=body), 200, 201)


def get(token: str, post_id: str) -> dict:
    return _ok(send(requests.get, f"{BASE}/blogs/posts/{post_id}", headers=_headers(token)), 200)


def is_live(post: dict) -> bool:
    return str(post.get("state", "")).upper() not in ("DRAFT", "")


def update(token: str, post_id: str, post: Post, live_now: bool) -> dict:
    """Edit the post itself while it has never been live, else its draft copy."""
    path = f"{BASE}/blogs/posts/{post_id}/draft" if live_now else f"{BASE}/blogs/posts/{post_id}"
    return _ok(send(requests.patch, path, headers=_headers(token), json=_fields(post)), 200)


def go_live(token: str, post_id: str, blog_id: str, live_now: bool) -> None:
    """Publish: push the draft copy live, or publish a post that never went live."""
    if live_now:
        resp = send(requests.post, f"{BASE}/blogs/posts/{post_id}/draft/push-live", headers=_headers(token))
        _ok(resp, 200, 204)
        return
    body = {"state": "PUBLISHED", "contentGroupId": blog_id}
    _ok(send(requests.patch, f"{BASE}/blogs/posts/{post_id}", headers=_headers(token), json=body), 200)


def schedule(token: str, post_id: str, when: datetime) -> None:
    body = {"id": post_id, "publishDate": when.astimezone(UTC).isoformat(timespec="seconds")}
    _ok(send(requests.post, f"{BASE}/blogs/posts/schedule", headers=_headers(token), json=body), 200, 204)


def find(token: str, blog_id: str, slug: str) -> dict | None:
    """The post whose address ends in this slug, if one exists."""
    params = {"slug__icontains": slug, "contentGroupId__eq": blog_id, "limit": 10}
    resp = send(requests.get, f"{BASE}/blogs/posts", headers=_headers(token), params=params)
    if resp.status_code != 200:
        return None
    for post in resp.json().get("results") or []:
        if str(post.get("slug", "")).rstrip("/").endswith(slug):
            return post
    return None
