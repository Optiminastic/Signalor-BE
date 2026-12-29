"""
What the Integrations screen and the agent do with connectors: list, connect,
disconnect, find a read action and run it. Always one brand's own connections:
the provider user id is derived from the organization here, never from a request.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.cache import cache

from apps.organizations.models import Organization

from .provider import (
    ActionInfo,
    Connection,
    ConnectorError,
    ConnectorProvider,
    NotConnected,
    configured,
    valid_slug,
)

# A short list on purpose: products a GEO and content team actually works in.
# Google Analytics and Shopify are not here on purpose: the brand connects those through
# Signalor's own integrations (the dashboard's Integrations page), which bind a property or
# a store and feed the dashboard. A second, separate connection here only failed.
FEATURED: tuple[tuple[str, str], ...] = (
    ("webflow", "Webflow"),
    ("notion", "Notion"),
    ("googledocs", "Google Docs"),
    ("googlesheets", "Google Sheets"),
    ("hubspot", "HubSpot"),
    ("linkedin", "LinkedIn"),
    ("airtable", "Airtable"),
    ("github", "GitHub"),
)
LOGOS = "https://logos.composio.dev/api"
NOT_SET_UP = "More apps are not set up on this server yet."
NOT_A_PRODUCT = "That is not a product name."
# The provider has no ready-made sign-in for this app; an auth config has to be added there by hand.
NO_MANAGED_SIGN_IN = "{name} can't be connected yet. It needs a one-time setup by the Signalor team first."
MAX_RESULT_CHARS = 8000
MAX_ACTIONS = 15


@dataclass(frozen=True)
class AppCard:
    slug: str
    name: str
    connected: bool
    status: str | None  # the provider's word when it is not live (expired, pending)
    logo_url: str


def user_id_for(organization: Organization) -> str:
    """The id the provider knows this brand by: opaque, never an email or a name."""
    return f"signalor-org-{organization.pk}"


def return_url_for(organization: Organization) -> str:
    """Where the provider sends the owner back: our own Integrations page, built here
    (never taken from the request, so it cannot be used as an open redirect)."""
    return f"{settings.GROWTH_AGENT_APP_URL.rstrip('/')}/dashboard/{organization.slug}/integrations"


def _require(provider: ConnectorProvider | None) -> ConnectorProvider:
    if provider is None:
        raise ConnectorError(NOT_SET_UP)
    return provider


def _best(connections: list[Connection]) -> dict[str, Connection]:
    """One connection per product, a live one winning over an expired or pending one."""
    best: dict[str, Connection] = {}
    for connection in connections:
        current = best.get(connection.toolkit)
        if current is None or (connection.live and not current.live):
            best[connection.toolkit] = connection
    return best


def cards(organization: Organization, provider: ConnectorProvider | None = None) -> list[AppCard]:
    provider = provider or configured()
    if provider is None:
        return []
    best = _best(provider.connections(user_id_for(organization)))
    names = dict(FEATURED)
    slugs = [slug for slug, _ in FEATURED] + sorted(set(best) - set(names))
    return [
        AppCard(
            slug=slug,
            name=names.get(slug, slug.title()),
            connected=slug in best and best[slug].live,
            status=best[slug].status if slug in best else None,
            logo_url=f"{LOGOS}/{slug}",
        )
        for slug in slugs
    ]


CONNECTED_CACHE_SECONDS = 60


def _connected_cache_key(organization: Organization) -> str:
    return f"growth:connected-apps:{organization.pk}"


def connected_names(organization: Organization) -> list[tuple[str, str]]:
    """(slug, name) of this brand's live apps, for the composer's status line.

    Kept for a minute and never raises: the line is shown on every Agent screen, so a
    slow or failing provider must not hold the page up or break it.
    """
    key = _connected_cache_key(organization)
    cached = cache.get(key)
    if cached is not None:
        return [tuple(row) for row in cached]
    try:
        names = [(card.slug, card.name) for card in cards(organization) if card.connected]
    except ConnectorError:
        return []
    cache.set(key, names, CONNECTED_CACHE_SECONDS)
    return names


def forget_connected(organization: Organization) -> None:
    """Called after connecting or disconnecting, so the status line is right at once."""
    cache.delete(_connected_cache_key(organization))


# What the provider says when an app has no sign-in set up for us, or it does not know the app.
# Both mean the same to the owner: it is not ready on our side.
_NOT_READY_MARKERS = ("managed credentials", "auth config not found", "Could not find toolkit")


def connect(organization: Organization, toolkit: str, provider: ConnectorProvider | None = None) -> str:
    """The provider's sign-in link for this product, for this brand."""
    slug = valid_slug(toolkit)
    if slug is None:
        raise ConnectorError(NOT_A_PRODUCT)
    try:
        return _require(provider or configured()).connect_link(
            slug.lower(), user_id_for(organization), return_url_for(organization)
        )
    except ConnectorError as exc:
        if any(marker in str(exc) for marker in _NOT_READY_MARKERS):
            name = dict(FEATURED).get(slug.lower(), slug.title())
            raise ConnectorError(NO_MANAGED_SIGN_IN.format(name=name)) from exc
        raise


def disconnect(organization: Organization, toolkit: str, provider: ConnectorProvider | None = None) -> int:
    """Removes this brand's own connections to one product. They are looked up by the
    brand's user id first, so another brand's connection id can never be deleted."""
    provider = _require(provider or configured())
    mine = [c for c in provider.connections(user_id_for(organization)) if c.toolkit == str(toolkit).lower()]
    for connection in mine:
        provider.disconnect(connection.id)
    forget_connected(organization)
    return len(mine)


def connected_slugs(organization: Organization, provider: ConnectorProvider) -> set[str]:
    return {c.toolkit for c in provider.connections(user_id_for(organization)) if c.live}


def find_read_actions(
    organization: Organization, toolkit: str, query: str, provider: ConnectorProvider | None = None
) -> list[ActionInfo]:
    """Read-only actions of a product this brand has connected."""
    provider = _require(provider or configured())
    slug = (valid_slug(toolkit) or "").lower()
    if slug not in connected_slugs(organization, provider):
        raise NotConnected(slug or str(toolkit))
    return [a for a in provider.actions(slug, query.strip()[:100]) if a.read_only][:MAX_ACTIONS]


def read(
    organization: Organization,
    action: str,
    arguments: dict[str, Any],
    provider: ConnectorProvider | None = None,
) -> str:
    """Runs one read-only action for this brand and returns its result as bounded text.
    Anything the provider does not tag read-only is refused here, whatever the caller says."""
    provider = _require(provider or configured())
    slug = valid_slug(action)
    info = provider.action(slug) if slug else None
    if info is None:
        raise ConnectorError("That action does not exist.")
    if not info.read_only:
        raise ConnectorError("That action changes data. Only read actions can run from here.")
    if info.toolkit not in connected_slugs(organization, provider):
        raise NotConnected(info.toolkit)
    result = provider.execute(info.slug, user_id_for(organization), arguments)
    return json.dumps(result, default=str)[:MAX_RESULT_CHARS]
