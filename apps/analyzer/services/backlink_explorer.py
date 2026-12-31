"""The Backlinks explorer pages: Backlinks, Anchors, Referring domains and Indexed pages,
plus the comparison Overview (the brand against up to four competitors).

Each page is one filtered, sorted, paged DataForSEO query. Filters arrive as plain query
parameters; ``parse_query`` keeps only known keys with checked values, so the canonical
query is both the DataForSEO task and the cache key. Answers are cached for a month per
domain and query in ``BacklinkProfileCache`` (see ``backlink_profile._cached``).

The view decides which domains a caller may look at; this module fetches and shapes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from apps.integrations.services import dataforseo

from .backlink_profile import _cached, _date, _int, bare_domain, get_overview

logger = logging.getLogger("apps")

PAGE_SIZE = 25
MAX_PAGE = 400  # DataForSEO caps offset; 400 x 25 = 10,000 rows
SECTIONS = ("backlinks", "anchors", "domains", "pages")
SORTS: dict[str, dict[str, str]] = {
    "backlinks": {
        "authority": "domain_from_rank,desc",
        "page_authority": "page_from_rank,desc",
        "newest": "first_seen,desc",
    },
    "anchors": {
        "backlinks": "backlinks,desc",
        "domains": "referring_domains,desc",
        "newest": "first_seen,desc",
    },
    "domains": {"authority": "rank,desc", "backlinks": "backlinks,desc", "newest": "first_seen,desc"},
    "pages": {
        "domains": "page_summary.referring_domains,desc",
        "backlinks": "page_summary.backlinks,desc",
    },
}
# Authority bands, as on the Overview's "referring domains by authority" table.
BANDS: dict[str, tuple[int, int]] = {
    "81-100": (81, 100),
    "61-80": (61, 80),
    "41-60": (41, 60),
    "21-40": (21, 40),
    "0-20": (0, 20),
}
CHOICES: dict[str, tuple[str, ...]] = {
    "follow": ("follow", "nofollow"),
    "kind": ("text", "image"),
    "status": ("live", "new", "lost"),
}
FILTER_KEYS: dict[str, tuple[str, ...]] = {
    "backlinks": ("q", "anchor", "from", "to", "follow", "kind", "status", "per_domain"),
    "anchors": ("q",),
    "domains": ("q", "band"),
    "pages": ("q", "broken"),
}
MAX_LEN = {"q": 100, "anchor": 300, "to": 500, "from": 255}


class QueryError(ValueError):
    """A filter value the explorer does not accept."""


@dataclass(frozen=True)
class Query:
    section: str
    filters: dict[str, str]
    sort: str
    page: int

    def key(self) -> str:
        """Short, stable cache key for this exact query."""
        raw = json.dumps([self.filters, self.sort, self.page], sort_keys=True)
        return f"{self.section}:{hashlib.sha1(raw.encode()).hexdigest()[:16]}"


def _clean(key: str, value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if key in CHOICES and value not in CHOICES[key]:
        raise QueryError(f"Unknown {key}.")
    if key == "band" and value not in BANDS:
        raise QueryError("Unknown authority band.")
    if key in ("per_domain", "broken"):
        return "1" if value in ("1", "true") else ""
    if key == "from":
        value = bare_domain(value)
    if len(value) > MAX_LEN.get(key, 20):
        raise QueryError(f"{key} is too long.")
    return value


def parse_query(section: str, params) -> Query:
    """Keep only this section's filters, with checked values; raise QueryError otherwise."""
    if section not in SECTIONS:
        raise QueryError("Unknown section.")
    filters = {}
    for key in FILTER_KEYS[section]:
        value = _clean(key, params.get(key) or "")
        if value:
            filters[key] = value
    sort = params.get("sort") or next(iter(SORTS[section]))
    if sort not in SORTS[section]:
        raise QueryError("Unknown sort.")
    try:
        page = min(max(int(params.get("page") or 1), 1), MAX_PAGE)
    except ValueError as exc:
        raise QueryError("Bad page.") from exc
    return Query(section, filters, sort, page)


def _like(value: str) -> str:
    return "%" + value.replace("%", "") + "%"


def _backlink_conditions(f: dict[str, str]) -> list:
    out: list = []
    if "q" in f:
        out.append(["url_from", "like", _like(f["q"])])
    if "anchor" in f:
        out.append(["anchor", "=", f["anchor"]])
    if "from" in f:
        out.append(["domain_from", "=", f["from"]])
    if "to" in f:
        out.append(["url_to", "=", f["to"]])
    if "follow" in f:
        out.append(["dofollow", "=", f["follow"] == "follow"])
    if "kind" in f:
        out.append(["item_type", "=", "anchor" if f["kind"] == "text" else "image"])
    if f.get("status") == "new":
        out.append(["is_new", "=", True])
    return out


def _conditions(query: Query) -> list:
    f = query.filters
    if query.section == "backlinks":
        return _backlink_conditions(f)
    out: list = []
    field = {"anchors": "anchor", "domains": "domain", "pages": "page"}[query.section]
    if "q" in f:
        out.append([field, "like", _like(f["q"])])
    if "band" in f:
        low, high = BANDS[f["band"]]
        out += [["rank", ">=", low], ["rank", "<=", high]]
    if "broken" in f:
        out.append(["status_code", ">=", 400])
    return out


def _joined(conditions: list) -> list:
    """[[a], [b]] -> [[a], "and", [b]] (DataForSEO's filter grammar)."""
    out: list = []
    for c in conditions:
        if out:
            out.append("and")
        out.append(c)
    return out


def dataforseo_task(query: Query) -> dict:
    """The DataForSEO task fields for one explorer query."""
    task: dict = {
        "limit": PAGE_SIZE,
        "offset": (query.page - 1) * PAGE_SIZE,
        "order_by": [SORTS[query.section][query.sort]],
    }
    filters = _joined(_conditions(query))
    if filters:
        task["filters"] = filters
    if query.section == "backlinks":
        task["mode"] = "one_per_domain" if query.filters.get("per_domain") else "as_is"
        task["backlinks_status_type"] = "lost" if query.filters.get("status") == "lost" else "live"
    return task


# ── Anchor labels ───────────────────────────────────────────────────────────
# Deterministic, so the same anchor always gets the same label.
SPAM_WORDS = (
    "pbn",
    "dofollow",
    "backlink",
    "casino",
    "betting",
    "viagra",
    "porn",
    "payday",
    "buy links",
    "guest post",
    "da 50",
    "pa 40",
    "seo service",
    "link building",
)
GENERIC_ANCHORS = {
    "click here",
    "here",
    "visit",
    "visit website",
    "visit site",
    "visit store",
    "website",
    "read more",
    "more",
    "view",
    "link",
    "this page",
    "this site",
    "source",
    "learn more",
    "home",
    "homepage",
    "official site",
    "shop now",
    "product page",
    "contact page",
}
_URLISH = re.compile(r"^(https?://|www\.)|^[\w-]+(\.[\w-]+)+(/\S*)?$")
_WORD = re.compile(r"[a-z0-9]{4,}")


def brand_tokens(name: str, domain: str) -> set[str]:
    """Words that mark an anchor as branded: the name's words and the domain's stem."""
    tokens = set(_WORD.findall((name or "").lower()))
    stem = (domain or "").split(".")[0].lower()
    if len(stem) >= 4:
        tokens.add(stem)
    return tokens


def anchor_label(anchor: str, tokens: set[str]) -> str:
    """empty | spam | url | branded | generic | keyword."""
    a = " ".join(anchor.lower().split())
    if not a:
        return "empty"
    if any(w in a for w in SPAM_WORDS):
        return "spam"
    if _URLISH.search(a):
        return "url"
    if any(t in a.replace(" ", "") for t in tokens):
        return "branded"
    return "generic" if a in GENERIC_ANCHORS else "keyword"


# ── Row shapes ──────────────────────────────────────────────────────────────
def _backlink_row(item: dict) -> dict:
    return {
        "url_from": item.get("url_from") or "",
        "domain_from": item.get("domain_from") or "",
        "title": (item.get("page_from_title") or "").strip(),
        "url_to": item.get("url_to") or "",
        "anchor": (item.get("anchor") or "").strip(),
        "kind": "image" if item.get("item_type") == "image" else "text",
        "dofollow": bool(item.get("dofollow")),
        "attributes": [str(a) for a in (item.get("attributes") or []) if a],
        "authority": _int(item.get("domain_from_rank")),
        "page_authority": _int(item.get("page_from_rank")),
        "first_seen": _date(item.get("first_seen")),
        "last_seen": _date(item.get("last_seen")),
        "is_new": bool(item.get("is_new")),
        "is_lost": bool(item.get("is_lost")),
    }


def _anchor_row(item: dict, tokens: set[str]) -> dict:
    anchor = (item.get("anchor") or "").strip()
    return {
        "anchor": anchor,
        "label": anchor_label(anchor, tokens),
        "backlinks": _int(item.get("backlinks")),
        "domains": _int(item.get("referring_domains")),
        "first_seen": _date(item.get("first_seen")),
        "lost_on": _date(item.get("lost_date")),
    }


def _domain_row(item: dict) -> dict:
    return {
        "domain": item.get("domain") or "",
        "authority": _int(item.get("rank")),
        "backlinks": _int(item.get("backlinks")),
        "linking_pages": _int(item.get("referring_pages")),
        "spam": _int(item.get("backlinks_spam_score")),
        "first_seen": _date(item.get("first_seen")),
        "lost_on": _date(item.get("lost_date")),
    }


def _page_row(item: dict) -> dict:
    meta = item.get("meta") or {}
    summary = item.get("page_summary") or {}
    return {
        "page": item.get("page") or "",
        "title": (meta.get("title") or "").strip(),
        "status": _int(item.get("status_code")) or None,
        "backlinks": _int(summary.get("backlinks")),
        "domains": _int(summary.get("referring_domains")),
        "external_links": _int(meta.get("external_links_count")),
        "internal_links": _int(meta.get("internal_links_count")),
        "checked_on": _date(item.get("fetch_time")),
    }


def shape_rows(section: str, items: list[dict], tokens: set[str]) -> list[dict]:
    if section == "anchors":
        return [_anchor_row(i, tokens) for i in items]
    shaper = {"backlinks": _backlink_row, "domains": _domain_row, "pages": _page_row}[section]
    return [shaper(i) for i in items]


def explore(target: dict, query: Query) -> dict:
    """One page of one section for ``target`` ({domain, name}), cached for a month."""
    domain = target["domain"]

    def fetch() -> dict:
        items, total = dataforseo.fetch_backlink_rows(domain, query.section, dataforseo_task(query))
        return {"items": items, "total": total}

    raw, fetched_at = _cached(domain, query.key(), fetch)
    rows = shape_rows(query.section, raw["items"], brand_tokens(target["name"], domain))
    return {
        "domain": domain,
        "section": query.section,
        "filters": query.filters,
        "sort": query.sort,
        "page": query.page,
        "page_size": PAGE_SIZE,
        "total": raw["total"],
        "rows": rows,
        "updated_at": fetched_at,
    }


# ── Comparison overview ─────────────────────────────────────────────────────
MAX_COMPARE = 5  # the brand and up to four competitors


def authority_bands(domain: str, total: int) -> dict[str, int]:
    """Referring domains per authority band. Four counted calls; 0-20 is the remainder."""

    def count(band: str) -> int:
        low, high = BANDS[band]
        return dataforseo.fetch_referring_domain_count(
            domain, _joined([["rank", ">=", low], ["rank", "<=", high]])
        )

    def fetch() -> dict:
        # The four counts are independent HTTP calls (no database use), so run them
        # together: the Overview's first load of the day is otherwise ~4x slower.
        bands = list(BANDS)[:-1]
        with ThreadPoolExecutor(max_workers=len(bands)) as pool:
            return dict(zip(bands, pool.map(count, bands), strict=True))

    counted, _ = _cached(domain, "bands", fetch)
    return {**counted, "0-20": max(total - sum(counted.values()), 0)}


def _intersection_row(item: dict, targets: list[str]) -> dict | None:
    entry = item.get("domain_intersection") or item
    per_target = [entry.get(str(i + 1)) or {} for i in range(len(targets))]
    present = [t for t in per_target if t.get("domain")]
    if not present:
        return None
    return {
        "domain": present[0]["domain"],
        "authority": max(_int(t.get("rank")) for t in present),
        "backlinks": [_int(t.get("backlinks")) for t in per_target],
    }


def link_gap(brand: str, competitors: list[str], limit: int = 10) -> list[dict]:
    """Sites linking to at least one competitor and not to the brand, strongest first."""
    if not brand or not competitors:
        return []
    key = hashlib.sha1(",".join(sorted(competitors)).encode()).hexdigest()[:16]

    def fetch() -> list:
        return dataforseo.fetch_domain_intersection(competitors, [brand], limit=limit)

    items, _ = _cached(brand, f"gap:{key}", fetch)
    rows = [r for r in (_intersection_row(i, competitors) for i in items) if r]
    return sorted(rows, key=lambda r: -r["authority"])[:limit]


def _bands_or_none(domain: str, total: int) -> dict[str, int] | None:
    """Authority bands, or None when DataForSEO refuses them (the rest still shows)."""
    try:
        return authority_bands(domain, total)
    except dataforseo.DataForSEOError as exc:
        logger.warning("backlink compare: authority bands failed for %s: %s", domain, exc)
        return None


def _gap_or_none(brand: str, rivals: list[str]) -> list[dict] | None:
    """The link gap, or None when the intersection lookup fails."""
    try:
        return link_gap(brand, rivals)
    except dataforseo.DataForSEOError as exc:
        logger.warning("backlink compare: link gap failed for %s vs %s: %s", brand, rivals, exc)
        return None


def _compare_rows(picked: list[dict]) -> tuple[list[dict], list[str]]:
    """One row per domain. The brand's own failure fails the request; a competitor
    that can't be fetched is left out and named, so one bad domain can't hide the page."""
    rows, skipped = [], []
    for t in picked:
        try:
            overview = get_overview(t["domain"])
        except dataforseo.DataForSEOError as exc:
            if t.get("is_brand"):
                raise
            logger.warning("backlink compare: overview failed for %s: %s", t["domain"], exc)
            skipped.append(t["domain"])
            continue
        total = overview["summary"]["referring_domains"]
        rows.append({**t, **overview, "bands": _bands_or_none(t["domain"], total)})
    return rows, skipped


def compare(targets: list[dict]) -> dict:
    """The comparison overview: headline numbers, 12 months, link mix, authority bands
    for each domain, and the link gap (with our offers) for the brand. Parts that
    DataForSEO refuses come back empty and flagged instead of failing the whole page."""
    from .marketplace import offers_for

    rows, skipped = _compare_rows(targets[:MAX_COMPARE])
    brand = next((r["domain"] for r in rows if r.get("is_brand")), "")
    rivals = [r["domain"] for r in rows if not r.get("is_brand")]
    gap = _gap_or_none(brand, rivals)
    offers = offers_for([g["domain"] for g in gap or []])
    for g in gap or []:
        offer = offers.get(g["domain"])
        g["offer"] = {**offer, "ai_cited": False} if offer else None
    return {
        "rows": rows,
        "gap": gap or [],
        "gap_targets": rivals,
        "gap_unavailable": gap is None,
        "unavailable": skipped,
    }
