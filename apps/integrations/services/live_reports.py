"""
Live Google Analytics and Search Console reports for any dates, one small query each.

The stored snapshots hold one 30-day rollup. This answers the questions they cannot
("how many visitors today", "which pages last week") by asking Google at that moment.
Both functions raise on failure; the caller decides what to tell the user.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from google.analytics.data_v1beta.types import DateRange, Dimension, Metric, OrderBy, RunReportRequest

from apps.integrations.models import Integration

from .ga4_realtime import _client as ga4_client
from .gsc import _bearer, _query

GA4_TIMEOUT_SECONDS = 15.0
GA4_METRICS = ("sessions", "totalUsers", "screenPageViews")
GA4_DIMENSIONS = {
    "total": "",
    "day": "date",
    "page": "pagePath",
    "landing_page": "landingPage",
    "source": "sessionSource",
    "channel": "sessionDefaultChannelGroup",
    "country": "country",
    "device": "deviceCategory",
}
GSC_DIMENSIONS = {
    "total": "",
    "day": "date",
    "query": "query",
    "page": "page",
    "country": "country",
    "device": "device",
}


@dataclass(frozen=True)
class Period:
    start: date
    end: date


def _iso_day(value: str) -> str:
    """GA4 writes a day as 20261228."""
    return f"{value[:4]}-{value[4:6]}-{value[6:]}" if len(value) == 8 and value.isdigit() else value


def _ga4_row(row, by: str) -> dict:
    sessions, users, views = (int(float(m.value or 0)) for m in row.metric_values)
    figures = {"sessions": sessions, "users": users, "page_views": views}
    if by == "total":
        return figures
    value = row.dimension_values[0].value or "(not set)"
    return {by: _iso_day(value) if by == "day" else value, **figures}


def ga4_report(integration: Integration, period: Period, by: str, limit: int) -> list[dict]:
    """Sessions, users and page views for ``period``, split by ``by`` (a ``GA4_DIMENSIONS`` key)."""
    client, property_path = ga4_client(integration)
    name = GA4_DIMENSIONS[by]
    order = (
        OrderBy(dimension=OrderBy.DimensionOrderBy(dimension_name=name))
        if by == "day"
        else OrderBy(metric=OrderBy.MetricOrderBy(metric_name=GA4_METRICS[0]), desc=True)
    )
    request = RunReportRequest(
        property=property_path,
        date_ranges=[DateRange(start_date=period.start.isoformat(), end_date=period.end.isoformat())],
        dimensions=[Dimension(name=name)] if name else [],
        metrics=[Metric(name=metric) for metric in GA4_METRICS],
        order_bys=[order],
        limit=limit,
    )
    response = client.run_report(request, timeout=GA4_TIMEOUT_SECONDS)
    return [_ga4_row(row, by) for row in response.rows]


def _gsc_row(row: dict, by: str) -> dict:
    figures = {
        "clicks": int(row.get("clicks", 0)),
        "impressions": int(row.get("impressions", 0)),
        "ctr_percent": round(float(row.get("ctr", 0.0)) * 100, 1),
        "position": round(float(row.get("position", 0.0)), 1),
    }
    return figures if by == "total" else {by: (row.get("keys") or [""])[0], **figures}


def _gsc_filters(query_contains: str, page_contains: str) -> list[dict]:
    wanted = (("query", query_contains), ("page", page_contains))
    return [{"dimension": d, "operator": "contains", "expression": text} for d, text in wanted if text]


def gsc_report(
    integration: Integration,
    period: Period,
    by: str,
    *,
    limit: int,
    query_contains: str = "",
    page_contains: str = "",
) -> list[dict]:
    """Clicks, impressions, click rate and position for ``period``, split by ``by``."""
    site_url = (integration.metadata or {}).get("site_url")
    if not site_url:
        raise ValueError("No Search Console property selected for this integration.")
    body: dict = {
        "startDate": period.start.isoformat(),
        "endDate": period.end.isoformat(),
        "dimensions": [GSC_DIMENSIONS[by]] if by != "total" else [],
        "rowLimit": limit,
        "dataState": "all",  # includes the newest days, which Google may still revise
    }
    filters = _gsc_filters(query_contains, page_contains)
    if filters:
        body["dimensionFilterGroups"] = [{"filters": filters}]
    return [_gsc_row(row, by) for row in _query(_bearer(integration), site_url, body)]
