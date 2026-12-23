"""Analytics: Google Analytics and Search Console, from the latest stored sync."""

from __future__ import annotations

from apps.analyzer.services.overview_kpis import ai_traffic
from apps.analyzer.services.overview_signals import analytics_signals

from ..scope import BrandScope, Query

NOT_CONNECTED = "not connected (Integrations page)"


def _ai_sessions(scope: BrandScope) -> dict | None:
    return ai_traffic(scope.run) if scope.run is not None else None


def summary(scope: BrandScope) -> dict:
    ga, gsc = analytics_signals(scope.organization)
    out: dict = {"google_analytics": NOT_CONNECTED, "search_console": NOT_CONNECTED}
    if ga:
        out["google_analytics"] = {
            "period": [ga["date_start"], ga["date_end"]],
            "sessions": ga["sessions"],
            "organic_sessions": ga["organic_sessions"],
            "sessions_trend": ga["sessions_trend"],
        }
    if gsc:
        out["search_console"] = {
            key: gsc[key]
            for key in (
                "clicks",
                "impressions",
                "position",
                "clicks_trend",
                "indexed_count",
                "not_indexed_count",
            )
            if key in gsc
        }
    return out


def detail(scope: BrandScope, _query: Query) -> dict:
    ga, gsc = analytics_signals(scope.organization)
    return {
        "google_analytics": ga or NOT_CONNECTED,
        "search_console": gsc or NOT_CONNECTED,
        "ai_referred_sessions": _ai_sessions(scope),
    }
