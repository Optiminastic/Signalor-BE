"""Rate limits for the console. Rates live in DEFAULT_THROTTLE_RATES (settings)."""

from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle


class AdminConsoleThrottle(UserRateThrottle):
    """Per staff user. Generous: one dashboard page makes a handful of calls."""

    scope = "admin_console"


class AdminConsoleExportThrottle(UserRateThrottle):
    """Per staff user, on top of the general limit: an export reads every row."""

    scope = "admin_console_export"


class AdminConsoleActionThrottle(UserRateThrottle):
    """Per staff user, on top of the general limit: actions that change data."""

    scope = "admin_console_action"


class AdminLoginThrottle(SimpleRateThrottle):
    """Per IP, always (the caller is anonymous at login)."""

    scope = "admin_login"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}
