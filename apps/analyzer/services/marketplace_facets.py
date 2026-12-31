"""The marketplace's filter groups and how many sites sit behind each choice. Pure: no DB.

Choices inside one group mean "any of these"; groups are combined with "and". A
group's own counts ignore that group's selection, so ticking "India" doesn't make
every other country read 0.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .marketplace import Filters

LOW_SPAM_MAX = 3  # percent; the product's "low spam" line
SPAM_LOW, SPAM_HIGH, SPAM_UNKNOWN = "low", "high", "unknown"
NO_COUNTRY = "none"

Row = dict
Test = Callable[[Row], bool]


def spam_band(row: Row) -> str:
    score = row["spam_score"]
    if score is None:
        return SPAM_UNKNOWN
    return SPAM_LOW if score <= LOW_SPAM_MAX else SPAM_HIGH


def country_key(row: Row) -> str:
    return row["country"] or NO_COUNTRY


def niche_keys(row: Row) -> set[str]:
    return {n.strip().lower() for n in row["niches"] if n.strip()}


def _tests(filters: Filters) -> dict[str, Test]:
    """One test per group that has a selection."""
    tests: dict[str, Test] = {}
    if filters.niches:
        niches = {n.strip().lower() for n in filters.niches}
        tests["niche"] = lambda row: bool(niches & niche_keys(row))
    if filters.countries:
        countries = {c if c == NO_COUNTRY else c.upper() for c in filters.countries}
        tests["country"] = lambda row: country_key(row) in countries
    if filters.spam:
        tests["spam"] = lambda row: spam_band(row) in filters.spam
    if filters.link_type:
        tests["link_type"] = lambda row: row["link_type"] == filters.link_type
    if filters.cited_only:
        tests["cited"] = lambda row: row["ai_cited"]
    return tests


def apply_filters(rows: list[Row], filters: Filters) -> list[Row]:
    tests = _tests(filters).values()
    return [row for row in rows if all(test(row) for test in tests)]


def _counted(counter: Counter, labels: dict[str, str]) -> list[dict]:
    ordered = sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    return [{"value": key, "label": labels.get(key, key), "count": n} for key, n in ordered]


def facets(rows: list[Row], filters: Filters) -> dict:
    tests = _tests(filters)

    def others(group: str) -> list[Row]:
        active = [test for name, test in tests.items() if name != group]
        return [row for row in rows if all(test(row) for test in active)]

    niche_labels: dict[str, str] = {}
    niches: Counter = Counter()
    for row in others("niche"):
        for label in row["niches"]:
            if label.strip():
                niche_labels.setdefault(label.strip().lower(), label.strip())
        niches.update(niche_keys(row))
    types = others("link_type")
    return {
        "niche": _counted(niches, niche_labels),
        "country": _counted(Counter(country_key(r) for r in others("country")), {}),
        "spam": _counted(Counter(spam_band(r) for r in others("spam")), {}),
        "link_type": _counted(
            Counter(r["link_type"] for r in types), {r["link_type"]: r["link_type_label"] for r in types}
        ),
        "cited": sum(1 for r in others("cited") if r["ai_cited"]),
    }
