"""Connect a blog for Content articles with the owner's own key: Webflow, Wix,
HubSpot or Ghost; or the owner's own webhook (we make its signing secret).

The key is checked with the platform first (network, outside any transaction),
then stored encrypted; only its last 4 characters are ever shown. When the
account has several blogs (Webflow collections, HubSpot blogs) and none was
picked, the choices are returned for the owner to pick from.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import asdict, dataclass
from urllib.parse import urlparse

from django.db import transaction

from apps.integrations.models import Integration
from apps.integrations.services import article_webhook, ghost_admin, hubspot_blog, webflow_cms, wix_blog
from apps.integrations.services.publish_errors import AccessRefused, PublishFailed, PublishUncertain

from .article_publishing import KEYED
from .article_senders_blogs import ghost_site, public_http

LABELS = {platform: label for platform, label, _ in KEYED}
KEY_MAX = 500
HINT_LENGTH = 4
WIX_SITE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
NEEDS = {
    "webflow": "a Webflow site token with the sites:read, cms:read and cms:write scopes",
    "wix": "a Wix API key with Manage Blog and Manage Ricos Documents permissions",
    "hubspot": "a HubSpot service key with the blog post scopes",
    "ghost": "the Admin API key of a Ghost custom integration",
    "webhook": "an https address that answers the test request with a 2xx status",
}


class ConnectError(Exception):
    def __init__(self, message: str, status: int = 400, choices: list[dict] | None = None):
        super().__init__(message)
        self.status = status
        self.choices = choices or []


@dataclass(frozen=True)
class ConnectRequest:
    platform: str
    key: str
    site: str = ""  # Wix: site ID or dashboard address; Ghost: the site's address
    choice: str = ""  # Webflow collection id or HubSpot blog id, when there are several


def _pick(options: list[tuple[str, str]], choice: str, what: str) -> str:
    """The chosen id; the only one when there is one; else ask (409 with the choices)."""
    ids = [i for i, _ in options]
    if choice in ids:
        return choice
    if len(options) == 1:
        return ids[0]
    raise ConnectError(
        f"Pick the {what} to publish articles to.", 409, [{"id": i, "label": n} for i, n in options]
    )


def _webflow(req: ConnectRequest) -> dict:
    found = webflow_cms.collections(req.key)
    chosen = _pick([(c.collection_id, c.label) for c in found], req.choice, "collection")
    col = next(c for c in found if c.collection_id == chosen)
    return {**asdict(col), "name": col.label}


def wix_site_id(raw: str) -> str:
    match = WIX_SITE.search(raw or "")
    if not match:
        raise ConnectError(
            "Paste the site ID: the part after /dashboard/ in your Wix site's dashboard address."
        )
    return match.group(0).lower()


def _wix(req: ConnectRequest) -> dict:
    site_id = wix_site_id(req.site)
    member = wix_blog.verify(wix_blog.Site(req.key, site_id))
    return {"site_id": site_id, "member_id": member, "name": f"Wix site {site_id[:8]}"}


def _hubspot(req: ConnectRequest) -> dict:
    found = hubspot_blog.blogs(req.key)
    chosen = _pick([(b.blog_id, b.name) for b in found], req.choice, "blog")
    blog = next(b for b in found if b.blog_id == chosen)
    return {"blog_id": blog.blog_id, "blog_url": blog.url, "name": blog.name}


def _ghost(req: ConnectRequest) -> dict:
    if not req.site.strip():
        raise ConnectError("Add your Ghost site's address.")
    site = ghost_site(req.site, req.key)
    title = ghost_admin.verify(site)
    return {"admin_url": site.admin_url, "name": title or urlparse(site.admin_url).netloc}


def _webhook(req: ConnectRequest) -> dict:
    url = req.site.strip()
    article_webhook.ping(public_http(url), url, req.key)
    return {"url": url, "name": urlparse(url).netloc}


CHECKS = {"webflow": _webflow, "wix": _wix, "hubspot": _hubspot, "ghost": _ghost, "webhook": _webhook}


def _checked(req: ConnectRequest) -> dict:
    label = LABELS[req.platform]
    try:
        return CHECKS[req.platform](req)
    except PublishUncertain as exc:
        raise ConnectError(f"{label} didn't answer in time. Try again.", 502) from exc
    except PublishFailed as exc:
        if req.platform == "webhook":
            raise ConnectError(f"The test request failed: {exc} It must answer with a 2xx status.") from exc
        if isinstance(exc, AccessRefused):
            raise ConnectError(f"{label} didn't accept that key. It needs {NEEDS[req.platform]}.") from exc
        raise ConnectError(str(exc)) from exc


def connect(org, req: ConnectRequest) -> dict:
    """Check the key with the platform, then store it; returns the saved details shown to the owner."""
    if req.platform not in CHECKS:
        raise ConnectError("Pick Webflow, Wix, HubSpot, Ghost or a webhook.")
    # A webhook's key is its signing secret, made here and shown once.
    key = secrets.token_urlsafe(32) if req.platform == "webhook" else req.key.strip()
    if not key or len(key) > KEY_MAX:
        raise ConnectError(f"Paste {NEEDS[req.platform]}.")
    meta = _checked(ConnectRequest(req.platform, key, req.site.strip(), req.choice.strip()))
    with transaction.atomic():
        account, _ = Integration.objects.select_for_update().get_or_create(
            organization=org, provider=req.platform
        )
        account.set_access_token(key)
        account.is_active = True
        account.metadata = {**meta, "key_hint": key[-HINT_LENGTH:]}
        account.save()
    saved = {"platform": req.platform, "name": meta.get("name", ""), "key_hint": key[-HINT_LENGTH:]}
    if req.platform == "webhook":
        saved["secret"] = key  # shown once, to check the signature
    return saved


def disconnect(org, platform: str) -> bool:
    """Forget the key. Returns False when nothing was connected."""
    if platform not in CHECKS:
        return False
    with transaction.atomic():
        account = Integration.objects.select_for_update().filter(organization=org, provider=platform).first()
        if account is None or not account.access_token_encrypted:
            return False
        account.access_token_encrypted = ""
        account.is_active = False
        account.save(update_fields=["access_token_encrypted", "is_active", "updated_at"])
        return True
