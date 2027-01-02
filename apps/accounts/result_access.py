"""What an unpaid account sees of its analysis results.

Anyone may run the Free analysis, but only a taste of the results is theirs until they pay.
Each result section is `visible`, `blurred` or `locked` for an unpaid account. Blurred sections
keep their shape and their first few rows, and every later row is masked on the server, so the
hidden data never reaches the browser. Locked sections are refused outright.

The split is one table (`SECTION_STATES`), so moving a section between states is a one-line edit.
The keys match the frontend's `features/catalyst/access.ts`.
"""

from __future__ import annotations

from typing import Any

from . import result_preview
from .models import Subscription
from .subscription_utils import is_internal_email, is_subscription_enforcement_enabled

VISIBLE = "visible"
BLURRED = "blurred"
LOCKED = "locked"

# About 20% visible, 40% blurred, 40% locked.
SECTION_STATES: dict[str, str] = {
    "overview": VISIBLE,
    "ai_readiness": VISIBLE,
    "rankings": VISIBLE,
    "prompts": BLURRED,
    "keywords": BLURRED,
    "cited_urls": BLURRED,
    "trends": BLURRED,
    "competitors": BLURRED,
    "actions": BLURRED,
    "ai_mentions": BLURRED,
    "backlinks": LOCKED,
    "content": LOCKED,
    "reports": LOCKED,
    "agent": LOCKED,
    "autofix": LOCKED,
    "site_audit": LOCKED,
}

# Sections that spend AI credits: a preview (see result_preview.py) never opens them.
PAID_TOOLS = frozenset({"agent", "autofix", "content"})
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Rows an unpaid account still sees for real in a blurred list, such as the first 3 actions.
BLURRED_KEEP_ROWS = 3

# Plain words, not filler characters: under the blur it reads as ordinary text, and if a row
# ever shows through the blur it says what it is.
MASKED_TEXT = "Upgrade to see this"

FEATURE_LOCKED_CODE = "feature_locked"

# URL route name -> section. Routes not listed here are never gated.
ROUTE_SECTIONS: dict[str, str] = {
    "overview-kpis": "overview",
    "overview-insights": "overview",
    "geo-pillars": "ai_readiness",
    "ai-recommendation-summary": "ai_readiness",
    "rankings": "rankings",
    "prompt-list-create": "prompts",
    "keyword-ranks": "keywords",
    "keyword-ranks-refresh": "keywords",
    "prompt-answer-texts": "prompts",
    "prompt-result-detail": "prompts",
    "prompt-backlinks": "prompts",
    "prompt-opportunities": "prompts",
    "prompt-opportunity-detail": "prompts",
    "prompt-coverage": "prompts",
    "prompt-answer-block": "prompts",
    "competitor-prompt-list": "prompts",
    "cited-domains": "cited_urls",
    "cited-urls": "cited_urls",
    "cited-page-inspect": "cited_urls",
    "citation-sources": "cited_urls",
    "citation-gaps": "cited_urls",
    # The first-visit popup: a taste of the sites, unlike the rest of `backlink-`.
    "backlink-cited-sites": "cited_urls",
    "top-sources": "cited_urls",
    "share-of-voice": "trends",
    "share-of-voice-competitors": "trends",
    "competitor-visibility-matrix": "trends",
    "visibility-series": "trends",
    "citation-trend": "trends",
    "projection": "trends",
    "competitor-list-create": "competitors",
    "competitor-detail": "competitors",
    "competitor-summary": "competitors",
    "competitor-compare": "competitors",
    "competitor-sources": "competitors",
    "competitor-site-audit": "competitors",
    "domain-analysis": "competitors",
    "domain-analytics": "competitors",
    "domain-authority": "competitors",
    "action-list": "actions",
    "action-stats": "actions",
    "geo-improvements": "actions",
    "first-wins": "actions",
    "answer-gap-faq": "actions",
    "qbr-report": "reports",
    "export-pdf": "reports",
    "plan": "reports",
    "agent-log": "agent",
    "agent-plan": "agent",
    "agent-plan-refresh": "agent",
    "ai-chat": "agent",
    "apply-geo-fixes": "autofix",
    "indexnow": "autofix",
    "crawler-logs": "site_audit",
    "crawler-access": "site_audit",
    "entity-resolution": "site_audit",
    "technical-checks": "site_audit",
    "crawl-essentials": "site_audit",
}

# Route name prefixes for families of routes.
PREFIX_SECTIONS: tuple[tuple[str, str], ...] = (
    ("backlink-", "backlinks"),
    ("outreach-", "backlinks"),
    ("content-", "content"),
    ("blog-composer-", "content"),
    ("blog-automation-", "content"),
    ("blog-generate", "content"),
    ("blog-post-detail", "content"),
    ("blog-sources", "content"),
    ("blog-title-ideas", "content"),
    ("blog-publish-network", "content"),
    ("blog-auto-publish-all", "content"),
    ("plan-", "reports"),
    ("auto-fix", "autofix"),
    ("sitemap-audit-", "site_audit"),
    ("schema-watch-", "site_audit"),
    ("rank-audit-", "site_audit"),
    ("run-site-audit", "site_audit"),
)


def section_for_route(url_name: str | None) -> str | None:
    """The section a route belongs to, or None when the route is never gated."""
    if not url_name:
        return None
    if url_name in ROUTE_SECTIONS:
        return ROUTE_SECTIONS[url_name]
    for prefix, section in PREFIX_SECTIONS:
        if url_name.startswith(prefix):
            return section
    return None


def has_full_access(email: str | None) -> bool:
    """Paid, trialing, internal, or the whole product when payment is not enforced."""
    if is_internal_email(email) or not is_subscription_enforcement_enabled():
        return True
    normalized = (email or "").strip().lower()
    if not normalized:
        return False
    sub = Subscription.objects.filter(email=normalized).first()
    return bool(sub and sub.is_active)


def _preview_states() -> dict[str, str]:
    return {s: state if s in PAID_TOOLS else VISIBLE for s, state in SECTION_STATES.items()}


def state_for(email: str | None, section: str) -> str:
    """`visible`, `blurred` or `locked` for this account and section."""
    return access_map(email).get(section, VISIBLE)


def request_state(email: str | None, section: str, method: str) -> str:
    """The section's state for one request. A preview opens a locked section for reading only."""
    state = state_for(email, section)
    if state != VISIBLE or SECTION_STATES.get(section) != LOCKED or has_full_access(email):
        return state
    return VISIBLE if method in READ_METHODS else LOCKED


def access_map(email: str | None) -> dict[str, str]:
    """Every section's state for this account, for the dashboard to draw."""
    if has_full_access(email):
        return {section: VISIBLE for section in SECTION_STATES}
    if result_preview.ends_at(email):
        return _preview_states()
    return dict(SECTION_STATES)


def _mask_leaf(value: Any) -> Any:
    """A placeholder with the same type as the real value, so the shape survives."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return 0
    if isinstance(value, str):
        return MASKED_TEXT
    if isinstance(value, list):
        return [_mask_leaf(item) for item in value]
    if isinstance(value, dict):
        return {key: _mask_leaf(item) for key, item in value.items()}
    return MASKED_TEXT


def _mask_row(row: Any) -> Any:
    masked = _mask_leaf(row)
    if isinstance(masked, dict):
        masked["locked"] = True
    return masked


def mask_payload(data: Any, keep: int = BLURRED_KEEP_ROWS) -> Any:
    """Keep the first `keep` rows of every long list and mask the rest, at any depth.

    The result has the same shape as the input, so the page draws it unchanged. Masked rows
    carry `locked: true` and no real value.
    """
    if isinstance(data, dict):
        return {key: mask_payload(value, keep) for key, value in data.items()}
    if isinstance(data, list):
        shown = [mask_payload(row, keep) for row in data[:keep]]
        return shown + [_mask_row(row) for row in data[keep:]]
    return data
