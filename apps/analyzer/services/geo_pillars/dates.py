"""Reading the dates pages and sitemaps give."""

from __future__ import annotations

from datetime import UTC, date, datetime


def parse_date(value: object) -> date | None:
    """An ISO date, or None when it is missing, broken, in the future or absurdly old."""
    try:
        found = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00")).date()
    except ValueError:
        return None
    return found if date(2000, 1, 1) <= found <= datetime.now(UTC).date() else None
