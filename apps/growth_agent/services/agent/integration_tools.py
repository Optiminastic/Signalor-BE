"""
What the brand has connected on the dashboard's Integrations page, for the agent:
Google Analytics, Search Console, the store or site platform, GitHub and Slack.

Read-only. ``get_integrations`` says what is connected, what each reads from, and
what is still missing (a Google sign-in with no property chosen reads nothing).
``get_store_data`` returns the latest synced figures of the connected store or
site. Only named, non-secret fields are ever read from an integration's metadata.
"""

from __future__ import annotations

from dataclasses import dataclass

from apps.integrations.models import Integration

from ...models import GrowthProgram
from . import owner_prompts
from .results import Failure, ToolResult

P = Integration.Provider
WHERE = "the dashboard's Integrations page"
MAX_ROWS = 10


@dataclass(frozen=True)
class Known:
    provider: str
    name: str
    # Metadata keys that name what it reads from, most specific first. Never a secret.
    bound_keys: tuple[str, ...]
    # What the agent can do with it, and through which tool.
    use: str
    # The key that must be set before any data can be read ("" when nothing has to be chosen).
    must_choose: str = ""
    snapshots: str = ""


KNOWN: tuple[Known, ...] = (
    Known(
        P.GOOGLE_ANALYTICS,
        "Google Analytics",
        ("property_name", "property_id"),
        "sessions, organic share, top pages and traffic sources: read_dashboard with area analytics",
        must_choose="property_id",
        snapshots="ga_snapshots",
    ),
    Known(
        P.GOOGLE_SEARCH_CONSOLE,
        "Google Search Console",
        ("site_url",),
        "Google clicks, impressions, position and top queries: read_dashboard with area analytics",
        must_choose="site_url",
        snapshots="gsc_snapshots",
    ),
    Known(
        P.SHOPIFY,
        "Shopify",
        ("shop_name", "shop_domain"),
        "orders, revenue and top products: get_store_data",
        snapshots="shopify_snapshots",
    ),
    Known(
        P.WOOCOMMERCE,
        "WooCommerce",
        ("site_name", "site_url"),
        "orders, revenue and top products: get_store_data",
        snapshots="woocommerce_snapshots",
    ),
    Known(
        P.WORDPRESS,
        "WordPress",
        ("site_name", "site_url"),
        "posts and pages published and updated: get_store_data",
        snapshots="wordpress_snapshots",
    ),
    Known(P.GITHUB, "GitHub", ("repo_full_name",), "auto-fix pull requests for site tasks"),
    Known(P.SLACK, "Slack", ("channel_name", "team_name"), "analysis reports posted to a channel"),
)
STORE_PROVIDERS = (P.SHOPIFY, P.WOOCOMMERCE, P.WORDPRESS)
NEEDS_PROPERTY = (
    "Signed in, but no property is chosen yet, so nothing can be read. The owner chooses it on {where}."
)
INTEGRATIONS_DESCRIPTION = (
    "Which of the brand's own tools are connected on the dashboard's Integrations page (Google "
    "Analytics, Search Console, Shopify, WooCommerce, WordPress, GitHub, Slack): what each reads from, "
    "when it last synced, what is still missing, and which tool reads its data. Call it before "
    "saying a tool is or is not connected, and when data you expected is missing."
)
STORE_DESCRIPTION = (
    "The latest synced figures from the brand's connected store or site: for Shopify and WooCommerce "
    "orders, revenue, average order value and top products; for WordPress posts and pages published "
    "and updated. Says so when none is connected or it has not synced yet."
)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _bound_to(known: Known, metadata: dict) -> str:
    return next((v for v in (_text(metadata.get(key)) for key in known.bound_keys) if v), "")


def _latest(integration: Integration, known: Known):
    return getattr(integration, known.snapshots).first() if known.snapshots else None


def _row(known: Known, integration: Integration | None) -> dict:
    if integration is None:
        return {"tool": known.name, "connected": False, "connect_on": WHERE}
    metadata = integration.metadata or {}
    row = {"tool": known.name, "connected": True, "use": known.use}
    bound = _bound_to(known, metadata)
    if bound:
        row["reads_from"] = bound
    if known.must_choose and not _text(metadata.get(known.must_choose)):
        row["problem"] = NEEDS_PROPERTY.format(where=WHERE)
    snapshot = _latest(integration, known)
    if snapshot is not None:
        row["last_sync"] = {"status": snapshot.sync_status, "on": snapshot.created_at.date().isoformat()}
    elif known.snapshots:
        row["last_sync"] = "not synced yet"
    return row


def _connected(program: GrowthProgram) -> dict[str, Integration]:
    rows = Integration.objects.filter(organization=program.organization, is_active=True)
    return {row.provider: row for row in rows}


def get_integrations(program: GrowthProgram, _args: dict) -> ToolResult:
    connected = _connected(program)
    rows = [_row(known, connected.get(known.provider)) for known in KNOWN]
    blocked = next((row for row in rows if "problem" in row), None)
    prompt = None
    if blocked is not None:
        prompt = owner_prompts.shortcut("dashboard_integrations", f"Choose a property for {blocked['tool']}.")
    live = sum(1 for row in rows if row["connected"])
    return ToolResult(
        data={"integrations": rows, "where": WHERE},
        stat=f"{live} of {len(rows)} tools connected",
        prompt=prompt,
    )


def _money(value) -> float:
    return float(value or 0)


def _store_figures(provider: str, snapshot) -> dict:
    if provider == P.WORDPRESS:
        return {
            "posts": snapshot.total_posts,
            "pages": snapshot.total_pages,
            "published_last_30_days": snapshot.published_posts_30d,
            "updated_last_30_days": snapshot.updated_posts_30d,
            "top_posts": list(snapshot.top_posts or [])[:MAX_ROWS],
        }
    return {
        "orders": snapshot.total_orders,
        "revenue": _money(snapshot.total_revenue),
        "average_order_value": _money(snapshot.average_order_value),
        "customers": snapshot.total_customers,
        "top_products": list(snapshot.top_products or [])[:MAX_ROWS],
    }


def get_store_data(program: GrowthProgram, _args: dict) -> ToolResult:
    connected = _connected(program)
    known = next((k for k in KNOWN if k.provider in STORE_PROVIDERS and k.provider in connected), None)
    if known is None:
        return ToolResult.fail(
            Failure.UNAVAILABLE,
            "No store or site is connected (Shopify, WooCommerce or WordPress).",
            f"The owner connects one on {WHERE}.",
            prompt=owner_prompts.shortcut("dashboard_integrations", "Connect your store or site."),
        )
    integration = connected[known.provider]
    snapshot = _latest(integration, known)
    if snapshot is None or snapshot.sync_status != "complete":
        state = "has not synced yet" if snapshot is None else f"last sync is {snapshot.sync_status}"
        return ToolResult.fail(Failure.UNAVAILABLE, f"{known.name} is connected but {state}.")
    return ToolResult.success(
        {
            "platform": known.name,
            "store": _bound_to(known, integration.metadata or {}),
            "period": {"from": snapshot.date_start.isoformat(), "to": snapshot.date_end.isoformat()},
            **_store_figures(known.provider, snapshot),
        },
        stat=f"read {known.name}",
    )
