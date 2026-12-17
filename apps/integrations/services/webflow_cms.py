"""Webflow CMS items for Content articles, with the site owner's own Site token.

Scopes the token needs: sites:read, cms:read, cms:write. Articles become items in
a CMS collection the owner picks (their blog). Drafts are staged items; going live
publishes the item. Webflow's API can't schedule, so neither can we.
"""

from __future__ import annotations

from dataclasses import dataclass

import requests

from .publish_errors import PublishFailed, refused, send

BASE = "https://api.webflow.com/v2"
MAX_SITES = 3
MAX_COLLECTIONS = 10
BLOG_WORDS = ("blog", "post", "article", "news")
BODY_WORDS = ("body", "content", "post")
SUMMARY_WORDS = ("summary", "excerpt", "description", "intro")


@dataclass(frozen=True)
class Collection:
    """A collection an article can go into, with where its title, body and summary go."""

    site_id: str
    collection_id: str
    label: str
    path: str  # the collection's address on the site, e.g. "blog"
    domain: str
    body_field: str
    summary_field: str


@dataclass(frozen=True)
class Item:
    title: str
    slug: str
    html: str
    summary: str


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _get(token: str, path: str, params: dict | None = None) -> dict:
    resp = send(requests.get, f"{BASE}{path}", headers=_headers(token), params=params, timeout=20)
    if resp.status_code != 200:
        raise refused("Webflow", resp)
    return resp.json()


def _pick(fields: list[dict], kind: str, words: tuple[str, ...]) -> str:
    matching = [f for f in fields if f.get("type") == kind and f.get("slug") not in ("name", "slug")]
    for field in matching:
        if any(w in str(field.get("slug", "")).lower() for w in words):
            return str(field["slug"])
    return str(matching[0]["slug"]) if matching and kind == "RichText" else ""


def _domain(site: dict) -> str:
    custom = [d.get("url") for d in site.get("customDomains") or [] if d.get("url")]
    return custom[0] if custom else f"{site.get('shortName', '')}.webflow.io"


def _collections(token: str, site: dict) -> list[Collection]:
    found = []
    listed = _get(token, f"/sites/{site['id']}/collections").get("collections") or []
    for col in listed[:MAX_COLLECTIONS]:
        fields = _get(token, f"/collections/{col['id']}").get("fields") or []
        body = _pick(fields, "RichText", BODY_WORDS)
        if not body:
            continue  # nowhere to put an article's text
        found.append(
            Collection(
                site_id=str(site["id"]),
                collection_id=str(col["id"]),
                label=f"{site.get('displayName') or 'Site'}: {col.get('displayName') or col.get('slug')}",
                path=str(col.get("slug") or ""),
                domain=_domain(site),
                body_field=body,
                summary_field=_pick(fields, "PlainText", SUMMARY_WORDS),
            )
        )
    return found


def collections(token: str) -> list[Collection]:
    """Collections with a rich-text field, blog-like ones first. Raises PublishFailed."""
    sites = (_get(token, "/sites").get("sites") or [])[:MAX_SITES]
    found = [c for site in sites for c in _collections(token, site)]
    if not found:
        raise PublishFailed(
            "No CMS collection with a rich text field was found. Add a Blog Posts collection in Webflow first."
        )
    return sorted(found, key=lambda c: not any(w in c.label.lower() for w in BLOG_WORDS))


def _fields(target: Collection, item: Item) -> dict:
    data = {"name": item.title.strip()[:256], "slug": item.slug, target.body_field: item.html}
    if target.summary_field and item.summary:
        data[target.summary_field] = item.summary.strip()[:256]
    return data


def save(token: str, target: Collection, item: Item, item_id: str = "") -> str:
    """Create a staged (draft) item, or update ``item_id``; returns the item id."""
    url = f"{BASE}/collections/{target.collection_id}/items"
    body = {"isDraft": True, "fieldData": _fields(target, item)}
    if item_id:
        resp = send(requests.patch, f"{url}/{item_id}", headers=_headers(token), json=body)
    else:
        resp = send(requests.post, url, headers=_headers(token), json=body)
    if resp.status_code not in (200, 201, 202):
        raise refused("Webflow", resp)
    return str(resp.json().get("id") or item_id)


def publish(token: str, target: Collection, item_id: str) -> None:
    """Publish one item to the live site. Raises PublishFailed when Webflow lists an error."""
    url = f"{BASE}/collections/{target.collection_id}/items/publish"
    resp = send(requests.post, url, headers=_headers(token), json={"itemIds": [item_id]})
    if resp.status_code not in (200, 202):
        raise refused("Webflow", resp)
    data = resp.json()
    if item_id not in [str(i) for i in data.get("publishedItemIds") or []]:
        errors = str(data.get("errors") or "")[:200]
        raise PublishFailed(f"Webflow didn't publish the item{': ' + errors if errors else '.'}")


def find(token: str, target: Collection, slug: str) -> str:
    """The id of the item with this slug, or "" (to check whether an unanswered create landed)."""
    items = _get(token, f"/collections/{target.collection_id}/items", {"slug": slug}).get("items") or []
    return str(items[0].get("id") or "") if items else ""


def page_url(target: Collection, slug: str) -> str:
    domain = target.domain.removeprefix("https://").removeprefix("http://").rstrip("/")
    return f"https://{domain}/{target.path}/{slug}" if target.path else f"https://{domain}/{slug}"
