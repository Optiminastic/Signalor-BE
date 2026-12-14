"""
Headlines for the owner from tool results ("scanned 1,240 citations"), shown next
to "Used 4 tools" above a chat reply. Pure; a missing number gives no headline.
"""

from __future__ import annotations


def _count(value: object) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def positioning(data: dict) -> str:
    headline = data.get("headline") or {}
    citations = _count(headline.get("citations_analysed"))
    if citations:
        return f"scanned {citations:,} citations"
    answers = _count(headline.get("answers_analysed"))
    return f"scanned {answers:,} AI answers" if answers else ""
