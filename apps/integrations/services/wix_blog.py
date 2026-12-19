"""Wix Blog posts for Content articles, with the account owner's own API key.

The key needs the Manage Blog and Manage Ricos Documents permissions, and the
site's ID (the part after /dashboard/ in the site's dashboard address). Wix wants
its own rich-content format, so the article's HTML is converted by Wix first.
"""

from __future__ import annotations

from dataclasses import dataclass

import requests

from .publish_errors import PublishFailed, refused, send

BASE = "https://www.wixapis.com"
MAX_CONVERT = 30000
EXCERPT_MAX = 500
SLUG_MAX = 100


@dataclass(frozen=True)
class Site:
    key: str
    site_id: str
    member_id: str = ""  # a site member to write as, used only if Wix asks for one


@dataclass(frozen=True)
class Post:
    title: str
    slug: str
    html: str
    excerpt: str


def _headers(site: Site) -> dict:
    return {"Authorization": site.key, "wix-site-id": site.site_id, "Content-Type": "application/json"}


def _post(site: Site, path: str, body: dict) -> requests.Response:
    return send(requests.post, f"{BASE}{path}", headers=_headers(site), json=body)


def _blog_refused(resp: requests.Response) -> PublishFailed:
    if resp.status_code == 428 or "BLOG_NOT_INSTALLED" in resp.text:
        return PublishFailed("This Wix site has no blog. Add the Wix Blog app to the site first.")
    return refused("Wix", resp)


def verify(site: Site) -> str:
    """Check the key reaches the site's blog; returns a member id to fall back on (or "")."""
    resp = _post(site, "/blog/v3/draft-posts/query", {"query": {"paging": {"limit": 1}}})
    if resp.status_code != 200:
        raise _blog_refused(resp)
    members = send(
        requests.get, f"{BASE}/members/v1/members", headers=_headers(site), params={"paging.limit": 1}
    )
    if members.status_code != 200:
        return ""
    found = members.json().get("members") or []
    return str(found[0].get("id") or "") if found else ""


def _ricos(site: Site, html: str) -> dict:
    if len(html) > MAX_CONVERT:
        raise PublishFailed("This article is too long for Wix's converter. Shorten it, or send it in parts.")
    resp = _post(site, "/ricos/v1/ricos-document/convert/to-ricos", {"html": html})
    if resp.status_code != 200:
        raise refused("Wix", resp)
    return resp.json().get("document") or {}


def _draft(site: Site, post: Post, with_member: bool) -> dict:
    draft = {
        "title": post.title.strip()[:200],
        "excerpt": post.excerpt.strip()[:EXCERPT_MAX],
        "seoSlug": post.slug[:SLUG_MAX],
        "richContent": _ricos(site, post.html),
    }
    if with_member and site.member_id:
        draft["memberId"] = site.member_id
    return draft


def create(site: Site, post: Post, live: bool) -> dict:
    """Create the post (published when ``live``); returns Wix's draft post."""
    body = {"draftPost": _draft(site, post, False), "publish": live, "fieldsets": ["URL"]}
    resp = _post(site, "/blog/v3/draft-posts", body)
    if resp.status_code == 400 and "member" in resp.text.lower() and site.member_id:
        # Refused before anything was made; Wix wants an author, so name one and ask again.
        body["draftPost"] = _draft(site, post, True)
        resp = _post(site, "/blog/v3/draft-posts", body)
    if resp.status_code not in (200, 201):
        raise _blog_refused(resp)
    return resp.json().get("draftPost") or {}


def update(site: Site, post_id: str, post: Post, live: bool) -> dict:
    draft = {"id": post_id, **_draft(site, post, False)}
    body = {"draftPost": draft, "action": "UPDATE_PUBLISH" if live else "UPDATE", "fieldsets": ["URL"]}
    resp = send(requests.patch, f"{BASE}/blog/v3/draft-posts/{post_id}", headers=_headers(site), json=body)
    if resp.status_code != 200:
        raise _blog_refused(resp)
    return resp.json().get("draftPost") or {}


def find(site: Site, title: str) -> dict | None:
    """The newest post with this exact title (Wix can't look drafts up by slug)."""
    query = {"query": {"filter": {"title": {"$eq": title.strip()[:200]}}, "paging": {"limit": 1}}}
    resp = _post(site, "/blog/v3/draft-posts/query", query)
    if resp.status_code != 200:
        return None
    found = resp.json().get("draftPosts") or []
    return found[0] if found else None


def page_url(draft: dict) -> str:
    url = draft.get("url") or {}
    return f"{url.get('base', '')}{url.get('path', '')}" if url.get("base") else ""


def dashboard_url(site: Site) -> str:
    return f"https://manage.wix.com/dashboard/{site.site_id}"
