"""
What the chat can put under a reply for the owner to act on, instead of only
describing where to click: a connect button, a question with choices, or a
shortcut to one screen.

Each is a small dict with a ``kind``; the frontend draws it (``PromptCards``).
The names of tools and screens come from the fixed tables here, never from the
model, so a card can't point at something that does not exist.
"""

from __future__ import annotations

from ..connectors.service import FEATURED

# Signalor's own tools: key -> (name, where it is connected, what it unlocks). "integrations" is
# the Agent's Integrations screen; "dashboard" is the dashboard's Integrations page.
CORE_TOOLS: dict[str, tuple[str, str, str]] = {
    "gmail": (
        "Gmail",
        "integrations",
        "Approved outreach emails and pitches are sent from the brand's own mailbox.",
    ),
    "hunter": ("Hunter", "integrations", "Finds editors' email addresses for outreach."),
    "apollo": ("Apollo", "integrations", "Finds editors' email addresses for outreach."),
    "buffer": ("Buffer", "integrations", "Approved social posts go to its queue."),
    "keyword_data": (
        "Semrush or Ahrefs",
        "integrations",
        "Keyword volumes and gaps from the brand's own account.",
    ),
    "search_console": ("Google Search Console", "dashboard", "Google clicks, index status and queries."),
    "google_analytics": ("Google Analytics", "dashboard", "Sessions, top pages and traffic sources."),
    "shopify": ("Shopify", "dashboard", "Orders, revenue and top products from your store."),
    "woocommerce": ("WooCommerce", "dashboard", "Orders, revenue and top products from your store."),
    "wordpress": ("WordPress", "dashboard", "Posts and pages on your site."),
}
APPS: dict[str, str] = dict(FEATURED)
APP_UNLOCKS = "The Agent can read it, and change it only after you approve."

# Screens the owner can be sent to: key -> (label, "tab" in the Agent or "page" of the dashboard, target).
PLACES: dict[str, tuple[str, str, str]] = {
    "approvals": ("Approvals", "tab", "approvals"),
    "integrations": ("Integrations", "tab", "integrations"),
    "activity": ("Activity", "tab", "activity"),
    "articles": ("Articles", "tab", "articles"),
    "guest_posts": ("Guest posts", "tab", "guest"),
    "google_business": ("Google Business", "tab", "business"),
    "prompts": ("Prompts", "tab", "prompts"),
    "indexing": ("Indexing", "tab", "indexing"),
    "tracking": ("Tracking", "tab", "tracking"),
    "runs": ("Runs and routines", "tab", "runs"),
    "brain": ("Brain", "tab", "brain"),
    "memory": ("Memory", "tab", "memory"),
    "weekly_report": ("Weekly report", "tab", "report"),
    "dashboard_overview": ("Overview", "page", ""),
    "dashboard_integrations": ("Integrations", "page", "integrations"),
    "prompt_tracker": ("Prompt Tracker", "page", "prompt-tracker"),
    "competitors": ("Competitors", "page", "competitors"),
    "site_actions": ("Actions", "page", "actions"),
    "content": ("Content", "page", "content"),
    "brand_profile": ("Brand profile", "page", "brand-profile"),
    "backlinks": ("Backlinks", "page", "backlinks"),
    "crawlers": ("Crawlers", "page", "crawlers"),
}

MAX_TEXT_CHARS = 200
MAX_OPTION_CHARS = 60
MIN_OPTIONS, MAX_OPTIONS = 2, 4


def clip(text: object, limit: int = MAX_TEXT_CHARS) -> str:
    return " ".join(str(text or "").split())[:limit]


def tool_keys() -> list[str]:
    """Every tool a connect button can be for. A name in both tables is our own tool."""
    return [*CORE_TOOLS, *(key for key in APPS if key not in CORE_TOOLS)]


def connect(tool: str, reason: str = "") -> dict | None:
    """A connect button for one tool, or None when ``tool`` is not one we know."""
    key = tool.strip().lower()
    if key in CORE_TOOLS:
        name, via, unlocks = CORE_TOOLS[key]
        return {"kind": "connect", "tool": key, "name": name, "via": via, "text": reason or unlocks}
    if key in APPS:
        return {
            "kind": "connect",
            "tool": key,
            "name": APPS[key],
            "via": "app",
            "text": reason or APP_UNLOCKS,
        }
    return None


def question(text: str, options: list[str]) -> dict:
    return {"kind": "question", "text": text, "options": options}


def shortcut(place: str, reason: str = "") -> dict | None:
    """A button to one screen, or None when ``place`` is not one we know."""
    entry = PLACES.get(place.strip().lower())
    if entry is None:
        return None
    label, target, key = entry
    return {"kind": "shortcut", "label": label, "target": target, "key": key, "text": reason}
