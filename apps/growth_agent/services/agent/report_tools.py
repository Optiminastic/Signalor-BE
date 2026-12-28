"""
Live traffic and search figures for the dates the owner asks about, and a live Google
position for any search. The dashboard's stored figures are one 30-day total; these
answer "today", "last week" and "this page".
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from django.utils import timezone

from apps.integrations.models import Integration
from core.llm import serper

from ...models import GrowthProgram
from ..rank_tracking import check, rules
from . import owner_prompts
from .results import Failure, ToolResult

logger = logging.getLogger("apps")
P = Integration.Provider
MAX_ROWS = 25
MAX_DAYS_BACK = 480  # Search Console keeps 16 months
MAX_FILTER_CHARS = 200
SERP_DEPTH = 100
TOP_RESULTS = 10
DEFAULT_DAYS = 28
GSC_NOTE = "Google adds Search Console data 2 to 3 days late, so the newest days may be missing or low."
GA4_NOTE = "Today's figures are still being collected, so they can rise."
UNREADABLE = "{name} did not answer. The owner may need to reconnect it on the dashboard's Integrations page."

_DATES = {
    "from": {"type": "string", "description": "First day, YYYY-MM-DD. For one day, use it for both."},
    "to": {"type": "string", "description": "Last day, YYYY-MM-DD, inclusive."},
}
TRAFFIC_DESCRIPTION = (
    "Live Google Analytics figures (sessions, users, page views) for any dates, today included, in total "
    "or split by day, page, landing page, source, channel, country or device. Use it for any question "
    "about visitors or traffic on given dates, e.g. 'how many people visited today' is from and to both "
    "today, by total. To compare two periods, call it twice."
)
TRAFFIC_PARAMETERS = {
    "type": "object",
    "properties": {
        **_DATES,
        "by": {
            "type": "string",
            "enum": ["total", "day", "page", "landing_page", "source", "channel", "country", "device"],
        },
    },
    "required": ["from", "to", "by"],
}
SEARCH_DESCRIPTION = (
    "Live Google Search Console figures (clicks, impressions, click rate, average position) for any dates, "
    "in total or split by day, query, page, country or device. Filter to one search term with "
    "query_contains or one page with page_contains. E.g. pages people reach from a term: by page with "
    "query_contains."
)
SEARCH_PARAMETERS = {
    "type": "object",
    "properties": {
        **_DATES,
        "by": {"type": "string", "enum": ["total", "day", "query", "page", "country", "device"]},
        "query_contains": {"type": "string"},
        "page_contains": {"type": "string"},
    },
    "required": ["from", "to", "by"],
}
POSITION_DESCRIPTION = (
    "Search Google right now for one search term and report where the brand and its top competitors "
    "appear in the results Google returns (up to 100, often fewer), and who holds the top 10. Works for any term, tracked or not, the "
    "brand's own name included. Use it for 'where do I rank for X'."
)
POSITION_PARAMETERS = {
    "type": "object",
    "properties": {"search": {"type": "string", "description": "What someone would type into Google."}},
    "required": ["search"],
}


def _day(value: object, fallback: date) -> date:
    return date.fromisoformat(value.strip()) if isinstance(value, str) and value.strip() else fallback


def _period(args: dict):
    """The asked-for dates, or a failure that says how to correct them."""
    from apps.integrations.services.live_reports import Period

    # A day of slack: the brand's own time zone can already be on tomorrow's date.
    today = timezone.localdate()
    try:
        end = _day(args.get("to"), today)
        start = _day(args.get("from"), end - timedelta(days=DEFAULT_DAYS - 1))
    except ValueError:
        return ToolResult.fail(Failure.INVALID, "Dates must be written YYYY-MM-DD.", f"Today is {today}.")
    oldest = today - timedelta(days=MAX_DAYS_BACK)
    if not oldest <= start <= end <= today + timedelta(days=1):
        hint = f"Use dates from {oldest} to {today}, with from no later than to."
        return ToolResult.fail(Failure.INVALID, "Those dates can't be read.", hint)
    return Period(start, end)


def _connection(program: GrowthProgram, provider: str, key: str, name: str) -> Integration | ToolResult:
    row = Integration.objects.filter(
        organization=program.organization, provider=provider, is_active=True
    ).first()
    if row is None:
        prompt = owner_prompts.shortcut("dashboard_integrations", f"Connect {name}.")
        return ToolResult.fail(Failure.UNAVAILABLE, f"{name} is not connected.", prompt=prompt)
    if not (row.metadata or {}).get(key):
        prompt = owner_prompts.shortcut("dashboard_integrations", f"Choose a property for {name}.")
        message = f"{name} is signed in, but no property is chosen yet."
        return ToolResult.fail(Failure.UNAVAILABLE, message, prompt=prompt)
    return row


def _split(args: dict, options: dict) -> str | ToolResult:
    by = args.get("by") or "total"
    if by in options:
        return by
    return ToolResult.fail(Failure.INVALID, f"Can't split by {by}.", f"Use one of: {', '.join(options)}.")


def _answer(name: str, period, by: str, rows: list[dict], note: str) -> ToolResult:
    data = {
        "source": f"{name}, read live just now",
        "from": period.start.isoformat(),
        "to": period.end.isoformat(),
        "by": by,
        "rows": rows,
        "note": note,
    }
    if not rows:
        data["empty"] = f"{name} has no data recorded for these dates."
    if len(rows) >= MAX_ROWS:
        data["more"] = f"Only {MAX_ROWS} rows are shown; there may be more."
    return ToolResult.success(data, stat=f"read {name}")


def _failed(name: str, program: GrowthProgram) -> ToolResult:
    logger.exception("growth agent: live %s report failed for program %s", name, program.pk)
    return ToolResult.fail(Failure.UNAVAILABLE, UNREADABLE.format(name=name))


def get_traffic(program: GrowthProgram, args: dict) -> ToolResult:
    from apps.integrations.services import live_reports

    name = "Google Analytics"
    period, by = _period(args), _split(args, live_reports.GA4_DIMENSIONS)
    connection = _connection(program, P.GOOGLE_ANALYTICS, "property_id", name)
    refused = next((v for v in (period, by, connection) if isinstance(v, ToolResult)), None)
    if refused is not None:
        return refused
    try:
        rows = live_reports.ga4_report(connection, period, by, MAX_ROWS)
    except Exception:  # noqa: BLE001 - Google's client raises many types; the owner gets one plain answer
        return _failed(name, program)
    return _answer(name, period, by, rows, GA4_NOTE if period.end >= timezone.localdate() else "")


def _filter(args: dict, key: str) -> str:
    value = args.get(key)
    return value.strip()[:MAX_FILTER_CHARS] if isinstance(value, str) else ""


def get_search_performance(program: GrowthProgram, args: dict) -> ToolResult:
    from apps.integrations.services import live_reports

    name = "Search Console"
    period, by = _period(args), _split(args, live_reports.GSC_DIMENSIONS)
    connection = _connection(program, P.GOOGLE_SEARCH_CONSOLE, "site_url", name)
    refused = next((v for v in (period, by, connection) if isinstance(v, ToolResult)), None)
    if refused is not None:
        return refused
    filters = {key: _filter(args, key) for key in ("query_contains", "page_contains")}
    try:
        rows = live_reports.gsc_report(connection, period, by, limit=MAX_ROWS, **filters)
    except Exception:  # noqa: BLE001 - as above
        return _failed(name, program)
    return _answer(name, period, by, rows, GSC_NOTE)


def check_google_position(program: GrowthProgram, args: dict) -> ToolResult:
    search = args.get("search")
    if not isinstance(search, str) or not search.strip():
        return ToolResult.fail(Failure.INVALID, "search is required.")
    term = " ".join(search.split())[: rules.MAX_KEYWORD_CHARS]
    raw = serper.search(term, num=SERP_DEPTH)
    if raw is None:
        return ToolResult.fail(Failure.UNAVAILABLE, "Google could not be searched just now. Try again later.")
    organic = [r for r in raw.get("organic") or [] if isinstance(r, dict) and r.get("link")]
    players = [p for p in check.competitors(program) if p.domain]
    found = rules.positions(organic, [p.domain for p in players])
    return ToolResult.success(
        {
            "search": term,
            "results_read": len(organic),
            "positions": [
                {
                    "brand": p.name,
                    "domain": p.domain,
                    "position": found[p.domain] or f"not in the {len(organic)} results read",
                }
                for p in players
            ],
            "top_results": [
                {"position": r.get("position") or i, "title": r.get("title", ""), "link": r["link"]}
                for i, r in enumerate(organic[:TOP_RESULTS], start=1)
            ],
            "note": "One search from a neutral US location, not personalised. The owner may see a different order.",
        },
        stat="searched Google",
    )
