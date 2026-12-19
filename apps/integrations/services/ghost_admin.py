"""Ghost posts for Content articles, with a custom integration's Admin API key.

The key ("id:secret") signs a 5-minute token for each request. The site address
is the owner's own, so the caller checks it's public and passes an HTTP session
that refuses private addresses (``Site.http``); this module never opens its own. Ghost has no separate draft for a live post,
so a live post can only be updated live.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime

import jwt
import requests

from .publish_errors import PublishFailed, refused, send

ACCEPT_VERSION = "v5.0"
TOKEN_SECONDS = 300
EXCERPT_MAX = 300


@dataclass(frozen=True)
class Site:
    admin_url: str  # already checked to be public, see clean_url
    key: str
    http: requests.Session


@dataclass(frozen=True)
class Post:
    title: str
    slug: str
    html: str
    excerpt: str


def _token(key: str) -> str:
    key_id, _, secret = key.partition(":")
    try:
        signing = bytes.fromhex(secret)
    except ValueError as exc:
        raise PublishFailed("That isn't a Ghost Admin API key. It looks like id:secret.") from exc
    if not key_id or not signing:
        raise PublishFailed("That isn't a Ghost Admin API key. It looks like id:secret.")
    now = int(time.time())
    payload = {"iat": now, "exp": now + TOKEN_SECONDS, "aud": "/admin/"}
    return jwt.encode(payload, signing, algorithm="HS256", headers={"kid": key_id})


def clean_url(raw: str) -> str:
    """The site's address with a scheme and without a trailing /ghost (not yet checked public)."""
    url = raw.strip().rstrip("/")
    if not url.startswith(("https://", "http://")):
        url = f"https://{url}"
    return url.removesuffix("/ghost")


def _call(site: Site, method: str, path: str, **kwargs):
    headers = {"Authorization": f"Ghost {_token(site.key)}", "Accept-Version": ACCEPT_VERSION}
    url = f"{clean_url(site.admin_url)}/ghost/api/admin{path}"
    return send(getattr(site.http, method), url, headers=headers, **kwargs)


def verify(site: Site) -> str:
    """The site's title. Raises PublishFailed when the key or address is wrong."""
    resp = _call(site, "get", "/site/")
    if resp.status_code != 200:
        raise refused("Ghost", resp)
    return str((resp.json().get("site") or {}).get("title") or "")


def _fields(post: Post) -> dict:
    return {
        "title": post.title.strip(),
        "slug": post.slug,
        "html": post.html,
        "custom_excerpt": post.excerpt.strip()[:EXCERPT_MAX],
    }


def _status(mode: str, when: datetime | None) -> dict:
    if mode == "live":
        return {"status": "published"}
    if mode == "scheduled" and when:
        return {"status": "scheduled", "published_at": when.astimezone(UTC).isoformat(timespec="seconds")}
    return {"status": "draft"}


def _one(resp) -> dict:
    if resp.status_code not in (200, 201):
        raise refused("Ghost", resp)
    return (resp.json().get("posts") or [{}])[0]


def create(site: Site, post: Post, mode: str, when: datetime | None = None) -> dict:
    body = {"posts": [{**_fields(post), **_status(mode, when)}]}
    return _one(_call(site, "post", "/posts/?source=html", json=body))


def update(site: Site, post_id: str, post: Post, mode: str, when: datetime | None = None) -> dict:
    current = _one(_call(site, "get", f"/posts/{post_id}/"))
    if current.get("status") == "published" and mode != "live":
        raise PublishFailed(
            "This post is already live on Ghost, and Ghost has no separate draft for it. Send it live to update it."
        )
    body = {"posts": [{**_fields(post), **_status(mode, when), "updated_at": current.get("updated_at")}]}
    return _one(_call(site, "put", f"/posts/{post_id}/?source=html", json=body))


def find(site: Site, slug: str) -> dict | None:
    resp = _call(site, "get", f"/posts/slug/{slug}/")
    return (resp.json().get("posts") or [None])[0] if resp.status_code == 200 else None


def edit_url(site: Site, post_id: str) -> str:
    return f"{clean_url(site.admin_url)}/ghost/#/editor/post/{post_id}"
