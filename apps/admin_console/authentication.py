"""DRF auth + permission for the admin console API.

Clients send ``Authorization: AdminToken <token>``. A distinct scheme (not
``Bearer``) keeps these tokens from ever being confused with better-auth JWTs or
public API keys, and console views list ONLY this authentication class.
"""

from __future__ import annotations

from rest_framework import authentication, exceptions
from rest_framework.permissions import BasePermission

from .services.tokens import is_console_staff, resolve_token

SCHEME = "AdminToken"


class AdminTokenAuthentication(authentication.BaseAuthentication):
    def authenticate(self, request):
        header = request.META.get("HTTP_AUTHORIZATION", "")
        parts = header.split()
        if len(parts) != 2 or parts[0] != SCHEME:
            return None
        user = resolve_token(parts[1])
        if user is None:
            raise exceptions.AuthenticationFailed("Session expired. Sign in again.")
        return (user, None)

    def authenticate_header(self, request):
        # Makes DRF answer 401 (not 403) for missing/invalid credentials.
        return SCHEME


class IsConsoleStaff(BasePermission):
    """Re-checked on every request from the database row, never from the token."""

    def has_permission(self, request, view):
        return is_console_staff(getattr(request, "user", None))
