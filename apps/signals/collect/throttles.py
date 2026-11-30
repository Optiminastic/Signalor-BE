"""Rate limits for the public collect endpoint: per IP and per site key, counted in
the shared cache (Redis in production). Rates live in DEFAULT_THROTTLE_RATES.

They fail open: if the cache is down, events are accepted and the outage logged.
This endpoint only writes anonymous analytics, so availability wins over strictness.
"""

from __future__ import annotations

import json
import logging

from rest_framework.throttling import SimpleRateThrottle

from .payload import MAX_BODY_BYTES

logger = logging.getLogger(__name__)


class _FailOpenThrottle(SimpleRateThrottle):
    def get_rate(self) -> str | None:
        """A scope missing from the rate table means no limit (logged), never a crash."""
        rate = self.THROTTLE_RATES.get(self.scope)
        if self.scope not in self.THROTTLE_RATES:
            logger.warning("signals: no rate configured for %s; not limiting", self.scope)
        return rate

    def allow_request(self, request, view) -> bool:
        try:
            return super().allow_request(request, view)
        except Exception:  # noqa: BLE001 - see module docstring
            logger.warning("signals: rate-limit store unavailable; accepting %s", self.scope)
            return True


class CollectIPThrottle(_FailOpenThrottle):
    scope = "signals_collect_ip"

    def get_cache_key(self, request, view) -> str:
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class CollectSiteThrottle(_FailOpenThrottle):
    scope = "signals_collect_site"

    def get_cache_key(self, request, view) -> str | None:
        body = request.body
        if len(body) > MAX_BODY_BYTES:
            return None  # the view refuses it; nothing to count
        try:
            site = json.loads(body).get("site")
        except (ValueError, AttributeError):
            return None
        return self.cache_format % {"scope": self.scope, "ident": str(site)[:40]} if site else None


class ServerCollectThrottle(_FailOpenThrottle):
    """Per server token (from the Authorization header); requests without one are
    refused by the view, so there's nothing to count."""

    scope = "signals_server_collect"

    def get_cache_key(self, request, view) -> str | None:
        token = request.META.get("HTTP_AUTHORIZATION", "").removeprefix("Bearer ").strip()
        return self.cache_format % {"scope": self.scope, "ident": token[-24:]} if token else None
