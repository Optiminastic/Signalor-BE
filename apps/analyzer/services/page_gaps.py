"""You vs the top cited page: where the cited page offers AI engines something yours does not."""

from __future__ import annotations

# A page serving fewer words than this without JavaScript is close to empty for a crawler.
THIN_SERVED_WORDS = 150


def _gap(signal: str, theirs: str, yours: str, advice: str) -> dict:
    return {"signal": signal, "theirs": theirs, "yours": yours, "advice": advice}


def _count_gap(label: str, key: str, theirs: dict, yours: dict) -> dict | None:
    if theirs[key] <= yours[key]:
        return None
    return _gap(
        label,
        str(theirs[key]),
        str(yours[key]),
        f"Add {label.lower()} that answer the question directly. AI engines lift from them.",
    )


def _freshness_gap(theirs: dict, yours: dict) -> dict | None:
    mine, other = yours["age_days"], theirs["age_days"]
    if other is None or (mine is not None and mine <= other):
        return None
    return _gap(
        "Freshness",
        f"Updated {other} days ago",
        "No visible date" if mine is None else f"Updated {mine} days ago",
        "Show a clear updated date and refresh the page. Engines prefer recently updated sources.",
    )


def _schema_gap(theirs: dict, yours: dict) -> dict | None:
    missing = [t for t in theirs["schema"] if t not in yours["schema"]]
    if not missing:
        return None
    return _gap(
        "Structured data",
        ", ".join(theirs["schema"]),
        ", ".join(yours["schema"]) or "None",
        f"Add {', '.join(missing)} markup so engines can read what the page is.",
    )


def _served_text_gap(theirs: dict, yours: dict) -> dict | None:
    if yours["words"] >= THIN_SERVED_WORDS or theirs["words"] <= yours["words"]:
        return None
    return _gap(
        "Text in the page source",
        f"{theirs['words']} words",
        f"{yours['words']} words",
        "Your page serves almost no text before JavaScript runs. Render it on the server so crawlers can read it.",
    )


def compare_signals(theirs: dict, yours: dict) -> list[dict]:
    """The gaps between the cited page's signals and the brand's own page, most useful first."""
    gaps = [
        _freshness_gap(theirs, yours),
        _count_gap("Tables", "tables", theirs, yours),
        _count_gap("Lists", "lists", theirs, yours),
        _count_gap("Question headings", "questions", theirs, yours),
        _schema_gap(theirs, yours),
        _served_text_gap(theirs, yours),
    ]
    return [g for g in gaps if g]
