"""
Per-route throttle classes.

Each subclass pins a ``scope`` string that ``DEFAULT_THROTTLE_RATES`` in
``config/settings/base.py`` looks up. Falls back to anon-rate keying for
unauthenticated requests so public endpoints (analyze, etc.) are still
bounded — DRF's UserRateThrottle uses request.user.pk when authenticated
and the client IP otherwise.

Rates live in ``config/settings/base.py``. Don't hardcode rates here.
"""

from rest_framework.throttling import UserRateThrottle


class ExpensiveThrottle(UserRateThrottle):
    """Full re-analysis, auto-fix runs, blog generation, geo re-fix."""

    scope = "expensive"


class AiChatThrottle(UserRateThrottle):
    """Per-message AI chat (Gemini-backed)."""

    scope = "ai_chat"


class DataForSEOThrottle(UserRateThrottle):
    """Routes that hit DataForSEO (domain analytics, citation enrich)."""

    scope = "dataforseo"


class FreeToolDailyThrottle(UserRateThrottle):
    """Free public tools that cost a vendor lookup: a daily cap per visitor IP."""

    scope = "free_tool_daily"


class SiteStackThrottle(UserRateThrottle):
    """One homepage read per address typed in onboarding."""

    scope = "site_stack"


class AuditStartThrottle(UserRateThrottle):
    """Sitemap/schema/rank audit kickoffs."""

    scope = "audit_start"


class GrowthAgentThrottle(UserRateThrottle):
    """Per-user cap on the Growth Agent API (keyed on the signed caller email)."""

    scope = "growth_agent"


class PollingThrottle(UserRateThrottle):
    """Status/list/detail reads — high but finite ceiling."""

    scope = "polling"


class AuthSendThrottle(UserRateThrottle):
    """OTP / email-link sends. Keyed per user; for anon, falls back to IP."""

    scope = "auth_send"


class LeadFormThrottle(UserRateThrottle):
    """Public lead forms (Contact sales). Anonymous, so keyed per IP."""

    scope = "lead_form"


class CheapReadsMixin:
    """For views whose GET is a cheap read the dashboard loads on many pages, while
    their writes (create, start, generate) stay strictly limited.

    Reads use the polling limit; every other method keeps the view's own
    ``throttle_classes``. Found 2026-12-01: GET prompts and GET competitors used the
    10/minute "expensive" limit, so normal navigation hit 429 and cards rendered
    empty."""

    read_throttle_classes = [PollingThrottle]
    READ_METHODS = ("GET", "HEAD", "OPTIONS")

    def get_throttles(self):
        if self.request.method in self.READ_METHODS:
            return [throttle() for throttle in self.read_throttle_classes]
        return super().get_throttles()
