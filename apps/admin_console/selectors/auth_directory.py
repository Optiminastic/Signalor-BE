"""Read-only view of the sign-in directory (better-auth's ``user`` + ``session``
tables, owned by the frontend in its own Postgres database).

The backend's own tables only learn about a person once they act (pay, create a
brand, run an analysis), so they can't answer "who signed up" or "who was here
this week". better-auth can. This adapter reads it, and only it:

* Optional. Configured by ``AUTH_DIRECTORY_DATABASE_URL``; unset → the
  ``NullAuthDirectory`` and the console falls back to backend-only data.
* Read-only. The connection is opened ``readonly``; only email, name, sign-up
  time, verification flag and the latest session timestamp are selected. Session
  tokens, IPs and user agents are never read.
* Bounded. Connect + statement timeouts, short cache, fails soft (an outage
  degrades the console to backend-only data instead of erroring).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger("apps")

CACHE_KEY = "admin_console:auth_directory:v1"
CACHE_SECONDS = 60

# Column names are better-auth's (camelCase, hence quoted). No user input is
# ever interpolated: the query has no parameters at all.
_DIRECTORY_SQL = """
    SELECT lower(u.email), u.name, u."createdAt", u."emailVerified", MAX(s."updatedAt")
    FROM "user" u
    LEFT JOIN "session" s ON s."userId" = u.id
    GROUP BY u.id
"""


@dataclass(frozen=True)
class DirectoryUser:
    email: str
    name: str
    signed_up_at: datetime | None
    email_verified: bool
    last_session_at: datetime | None


class AuthDirectory(Protocol):
    available: bool

    def all_users(self) -> dict[str, DirectoryUser]: ...


class NullAuthDirectory:
    available = False

    def all_users(self) -> dict[str, DirectoryUser]:
        return {}


class PostgresAuthDirectory:
    available = True

    def __init__(self, dsn: str):
        self._dsn = dsn

    def all_users(self) -> dict[str, DirectoryUser]:
        cached = cache.get(CACHE_KEY)
        if cached is not None:
            return cached
        try:
            users = self._fetch()
        except Exception:
            logger.exception("admin_console: auth directory unavailable; using backend data only")
            return {}
        cache.set(CACHE_KEY, users, CACHE_SECONDS)
        return users

    def _fetch(self) -> dict[str, DirectoryUser]:
        import psycopg2

        conn = psycopg2.connect(self._dsn, connect_timeout=5, options="-c statement_timeout=10000")
        try:
            conn.set_session(readonly=True, autocommit=True)
            with conn.cursor() as cur:
                cur.execute(_DIRECTORY_SQL)
                rows = cur.fetchall()
        finally:
            conn.close()
        return {
            email: DirectoryUser(
                email=email,
                name=name or "",
                signed_up_at=created,
                email_verified=bool(verified),
                last_session_at=last_session,
            )
            for email, name, created, verified, last_session in rows
            if email
        }


def get_auth_directory() -> AuthDirectory:
    dsn = getattr(settings, "AUTH_DIRECTORY_DATABASE_URL", "")
    return PostgresAuthDirectory(dsn) if dsn else NullAuthDirectory()
