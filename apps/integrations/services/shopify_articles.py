"""Create and update Shopify blog articles for Content articles.

Separate from ``shopify.create_shopify_blog_article`` (Growth Agent) so errors say
whether an article may have been created (see publish_errors), and so an
article can be updated or scheduled instead of always created.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import requests

from .publish_errors import PublishFailed, refused, send
from .shopify import API_VERSION


@dataclass(frozen=True)
class ShopifyArticle:
    title: str
    html: str
    summary: str
    handle: str
    mode: str  # draft | live | scheduled
    publish_at: datetime | None = None


@dataclass(frozen=True)
class SavedArticle:
    article_id: str
    blog_id: str
    url: str
    edit_url: str


def _headers(integration) -> dict:
    if "write_content" not in str(integration.metadata.get("scope", "")):
        raise PublishFailed(
            "Shopify needs permission to write blog posts. Reconnect Shopify in Integrations."
        )
    return {"X-Shopify-Access-Token": integration.get_access_token(), "Content-Type": "application/json"}


def _base(integration) -> str:
    return f"https://{integration.metadata.get('shop_domain', '')}/admin/api/{API_VERSION}"


def first_blog(integration) -> str:
    """The store's first blog; Shopify stores always start with one ("News")."""
    resp = send(
        requests.get, f"{_base(integration)}/blogs.json?limit=1", headers=_headers(integration), timeout=20
    )
    if resp.status_code != 200:
        raise refused("Shopify", resp)
    blogs = resp.json().get("blogs") or []
    if not blogs:
        raise PublishFailed("This Shopify store has no blog. Add one under Online Store, then Blog posts.")
    return str(blogs[0].get("id"))


def _body(article: ShopifyArticle) -> dict:
    body = {
        "title": article.title.strip(),
        "body_html": article.html,
        "summary_html": article.summary.strip(),
        "handle": article.handle,
        "published": article.mode != "draft",
    }
    if article.mode == "scheduled" and article.publish_at:
        body["published_at"] = article.publish_at.astimezone(UTC).isoformat(timespec="seconds")
    return {"article": body}


def save_article(integration, article: ShopifyArticle, existing: SavedArticle | None = None) -> SavedArticle:
    """Create the article, or update ``existing``. Raises PublishFailed / PublishUncertain."""
    blog = existing.blog_id if existing else first_blog(integration)
    url = f"{_base(integration)}/blogs/{blog}/articles"
    if existing:
        resp = send(
            requests.put,
            f"{url}/{existing.article_id}.json",
            headers=_headers(integration),
            json=_body(article),
        )
    else:
        resp = send(requests.post, f"{url}.json", headers=_headers(integration), json=_body(article))
    if resp.status_code not in (200, 201):
        raise refused("Shopify", resp)
    data = resp.json().get("article") or {}
    aid = str(data.get("id") or "")
    shop = integration.metadata.get("shop_domain", "")
    page = f"https://{shop}/blogs/{data.get('blog_handle') or 'news'}/{data.get('handle') or article.handle}"
    return SavedArticle(aid, blog, page, f"https://{shop}/admin/articles/{aid}")
