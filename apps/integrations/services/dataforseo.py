"""
DataForSEO Backlinks API client.

Provides batch enrichment of domain authority and backlink metrics for the
Citation Authority panel.

Auth: HTTP Basic with DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD env vars.
Endpoints used (live mode = no queue, immediate response):
    POST /v3/backlinks/bulk_ranks/live              -> rank (0-1000)
    POST /v3/backlinks/bulk_referring_domains/live  -> referring_domains, backlinks
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

import requests
from django.conf import settings

logger = logging.getLogger("apps")

API_BASE = "https://api.dataforseo.com/v3"
TIMEOUT_SECONDS = 30
DATAFORSEO_OK_STATUS = 20000


class DataForSEONotConfigured(RuntimeError):
    """Raised when DataForSEO credentials are missing from settings."""


class DataForSEOError(RuntimeError):
    """Raised when DataForSEO returns a non-success status code."""


def _auth() -> tuple[str, str]:
    login = getattr(settings, "DATAFORSEO_LOGIN", "") or ""
    password = getattr(settings, "DATAFORSEO_PASSWORD", "") or ""
    if not login or not password:
        raise DataForSEONotConfigured("DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD env vars are not set.")
    return (login, password)


def _post(
    path: str,
    payload: list[dict],
    *,
    timeout: int = TIMEOUT_SECONDS,
    max_retries: int = 3,
    check_tasks: bool = True,
) -> dict:
    """POST one or more tasks. Slow, paid endpoints pass a longer timeout and fewer
    retries: every retry is billed again. Task-based endpoints (task_post) pass
    check_tasks=False and read each task's own status (20100 = created)."""
    from apps.integrations._http import request_with_retry

    resp = request_with_retry(
        "POST",
        f"{API_BASE}{path}",
        json=payload,
        auth=_auth(),
        timeout=timeout,
        max_retries=max_retries,
    )
    # Translate HTTP-level errors to DataForSEOError so callers (and the
    # DomainAnalyticsView exception handler) can surface a clean 502/503
    # instead of a raw 500. 402 = account out of credits / billing problem.
    if resp.status_code == 402:
        raise DataForSEOError(
            f"{path}: 402 Payment Required — DataForSEO account is out of credits or has a billing issue."
        )
    if not resp.ok:
        raise DataForSEOError(f"{path}: HTTP {resp.status_code} from DataForSEO upstream.")
    body = resp.json()
    if body.get("status_code") != DATAFORSEO_OK_STATUS:
        raise DataForSEOError(f"{path}: {body.get('status_code')} {body.get('status_message')}")
    # DataForSEO returns 200/20000 at the envelope level even when individual
    # tasks fail (auth scope, missing subscription, malformed target). Surface
    # the first per-task failure so callers see the real problem.
    for task in (body.get("tasks") or []) if check_tasks else []:
        task_status = task.get("status_code")
        if task_status and task_status != DATAFORSEO_OK_STATUS:
            raise DataForSEOError(f"{path}: {task_status} {task.get('status_message')}")
    return body


post_live = _post  # public name for callers outside this module


def get_task_result(path: str, *, timeout: int = TIMEOUT_SECONDS) -> dict:
    """GET a task-based result (task_get). Free to call. Per-task statuses such as
    "in queue" are returned to the caller, not raised; only transport, auth or
    envelope failures raise."""
    from apps.integrations._http import request_with_retry

    resp = request_with_retry("GET", f"{API_BASE}{path}", auth=_auth(), timeout=timeout, max_retries=1)
    if resp.status_code == 402:
        raise DataForSEOError(f"{path}: 402 Payment Required.")
    if not resp.ok:
        raise DataForSEOError(f"{path}: HTTP {resp.status_code} from DataForSEO upstream.")
    body = resp.json()
    if body.get("status_code") != DATAFORSEO_OK_STATUS:
        raise DataForSEOError(f"{path}: {body.get('status_code')} {body.get('status_message')}")
    return body


def _extract_items(body: dict) -> list[dict]:
    """Flatten DataForSEO's tasks -> result -> items envelope into a single list."""
    items: list[dict] = []
    for task in body.get("tasks") or []:
        for result in task.get("result") or []:
            for item in result.get("items") or []:
                items.append(item)
    return items


def fetch_domain_metrics(domains: Iterable[str]) -> dict[str, dict]:
    """
    Batch-fetch backlink metrics for a set of bare domains (no scheme/path).

    Returns {domain: {"referring_domains": int, "backlinks": int, "rank": int}}.
    Domains with no data appear with zero values.
    """
    targets = sorted({d.strip().lower() for d in domains if d and d.strip()})
    if not targets:
        return {}

    rd_body = _post(
        "/backlinks/bulk_referring_domains/live",
        [{"targets": targets}],
    )
    rank_body = _post(
        "/backlinks/bulk_ranks/live",
        [{"targets": targets}],
    )

    rd_by_target = {
        (row.get("target") or "").lower(): row for row in _extract_items(rd_body) if row.get("target")
    }
    rank_by_target = {
        (row.get("target") or "").lower(): row for row in _extract_items(rank_body) if row.get("target")
    }

    out: dict[str, dict] = {}
    for d in targets:
        rd_row = rd_by_target.get(d, {})
        rank_row = rank_by_target.get(d, {})
        out[d] = {
            "referring_domains": int(rd_row.get("referring_domains") or 0),
            "backlinks": int(rd_row.get("backlinks") or 0),
            "rank": int(rank_row.get("rank") or 0),
        }
    return out


# Google Ads Keyword Planner rejects any term over 80 characters or 10 words,
# and DataForSEO passes that rejection straight through. Tracked prompts are
# conversational sentences, so a good share of them fail this check — they are
# filtered out before the call rather than costing a task that errors.
KEYWORD_MAX_CHARS = 80
KEYWORD_MAX_WORDS = 10
# Per-task keyword ceiling for the Google Ads endpoint.
KEYWORD_BATCH_SIZE = 1000


def is_volume_eligible(keyword: str) -> bool:
    """True when Google Ads will accept ``keyword`` for a search-volume lookup."""
    text = (keyword or "").strip()
    if not text:
        return False
    return len(text) <= KEYWORD_MAX_CHARS and len(text.split()) <= KEYWORD_MAX_WORDS


def _result_rows(body: dict) -> list[dict]:
    """Flatten tasks -> result for endpoints whose result IS the row list.

    Keywords Data returns rows directly under ``result``, unlike the Labs
    endpoints that nest them one level deeper under ``items``.
    """
    rows: list[dict] = []
    for task in body.get("tasks") or []:
        for row in task.get("result") or []:
            if isinstance(row, dict):
                rows.append(row)
    return rows


def fetch_search_volume(keywords: Iterable[str], *, location_code: int | None = 2840) -> dict[str, int]:
    """
    DataForSEO Keywords Data — Google Ads Search Volume.

    Returns ``{keyword_lower: average monthly searches}`` for every term Google
    returned a figure for. Terms Google has no data on are returned as 0, which
    is a real answer ("nobody searches this"), distinct from a term that was
    never looked up and so is absent from the mapping.

    Ineligible terms (see ``is_volume_eligible``) are skipped, not sent.
    ``location_code=None`` asks for worldwide searches in any language.
    """
    eligible = sorted({k.strip().lower() for k in keywords if is_volume_eligible(k)})
    if not eligible:
        return {}

    place = {"location_code": location_code, "language_code": "en"} if location_code else {}
    out: dict[str, int] = {}
    for start in range(0, len(eligible), KEYWORD_BATCH_SIZE):
        batch = eligible[start : start + KEYWORD_BATCH_SIZE]
        body = _post(
            "/keywords_data/google_ads/search_volume/live",
            [{"keywords": batch, **place}],
        )
        for row in _result_rows(body):
            term = (row.get("keyword") or "").strip().lower()
            if not term:
                continue
            out[term] = int(row.get("search_volume") or 0)
    return out


def fetch_keyword_difficulty(keywords: Iterable[str], *, location_code: int = 2840) -> dict[str, int]:
    """
    DataForSEO Labs — Bulk Keyword Difficulty (0-100, how hard it is to rank in
    Google's top 10). Returns ``{keyword_lower: difficulty}`` for terms it scored.
    """
    eligible = sorted({k.strip().lower() for k in keywords if is_volume_eligible(k)})
    if not eligible:
        return {}
    out: dict[str, int] = {}
    for start in range(0, len(eligible), KEYWORD_BATCH_SIZE):
        batch = eligible[start : start + KEYWORD_BATCH_SIZE]
        body = _post(
            "/dataforseo_labs/google/bulk_keyword_difficulty/live",
            [{"keywords": batch, "location_code": location_code, "language_code": "en"}],
        )
        for item in _extract_items(body):
            term = (item.get("keyword") or "").strip().lower()
            if term and item.get("keyword_difficulty") is not None:
                out[term] = int(item["keyword_difficulty"])
    return out


def _normalize_target(domain: str) -> str:
    """Strip scheme, www., trailing slash. DataForSEO Labs expects bare domain."""
    d = (domain or "").strip().lower()
    for prefix in ("https://", "http://"):
        if d.startswith(prefix):
            d = d[len(prefix) :]
    if d.startswith("www."):
        d = d[4:]
    return d.rstrip("/").split("/")[0]


def _first_result(body: dict) -> dict:
    for task in body.get("tasks") or []:
        for result in task.get("result") or []:
            return result
    return {}


def fetch_domain_overview(domain: str, location_code: int = 2840) -> dict:
    """
    DataForSEO Labs — Domain Rank Overview.

    Returns headline organic + paid metrics for a domain (estimated traffic,
    keyword count, traffic value in USD). location_code 2840 = United States;
    a domain with global presence still gets the largest dataset from US.
    """
    target = _normalize_target(domain)
    if not target:
        return {}
    body = _post(
        "/dataforseo_labs/google/domain_rank_overview/live",
        [{"target": target, "location_code": location_code, "language_code": "en"}],
    )
    result = _first_result(body)
    items = result.get("items") or []
    if not items:
        return {}
    metrics = items[0].get("metrics") or {}
    organic = metrics.get("organic") or {}
    paid = metrics.get("paid") or {}
    return {
        "organic_keywords": int(organic.get("count") or 0),
        "organic_traffic": int(organic.get("etv") or 0),
        "organic_value_usd": float(organic.get("estimated_paid_traffic_cost") or 0.0),
        "paid_keywords": int(paid.get("count") or 0),
        "paid_traffic": int(paid.get("etv") or 0),
        "paid_value_usd": float(paid.get("estimated_paid_traffic_cost") or 0.0),
    }


def fetch_ranked_keywords(domain: str, *, limit: int = 50, location_code: int = 2840) -> list[dict]:
    """
    DataForSEO Labs — Ranked Keywords.

    Returns up to ``limit`` keywords the domain ranks for, ordered by
    estimated traffic value (etv) descending. Each item:
    {keyword, position, search_volume, etv, url}.
    """
    target = _normalize_target(domain)
    if not target:
        return []
    body = _post(
        "/dataforseo_labs/google/ranked_keywords/live",
        [
            {
                "target": target,
                "location_code": location_code,
                "language_code": "en",
                "limit": min(max(limit, 1), 100),
                "order_by": ["ranked_serp_element.serp_item.etv,desc"],
            }
        ],
    )
    out: list[dict] = []
    for item in _first_result(body).get("items") or []:
        kw_data = item.get("keyword_data") or {}
        kw_info = kw_data.get("keyword_info") or {}
        ranked = (item.get("ranked_serp_element") or {}).get("serp_item") or {}
        out.append(
            {
                "keyword": kw_data.get("keyword") or "",
                "position": int(ranked.get("rank_absolute") or ranked.get("rank_group") or 0),
                "search_volume": int(kw_info.get("search_volume") or 0),
                "etv": float(ranked.get("etv") or 0.0),
                "url": ranked.get("url") or "",
            }
        )
    return out


# DataForSEO location_code -> ISO alpha-2. Curated set spans all 8 regions
# (NA, SA, EU, ME, AF, AS, SEA, OC) so the World Presence map covers the
# globe without paying for 195 country lookups.
GEO_COUNTRIES: list[tuple[int, str, str]] = [
    (2840, "US", "United States"),
    (2124, "CA", "Canada"),
    (2484, "MX", "Mexico"),
    (2076, "BR", "Brazil"),
    (2032, "AR", "Argentina"),
    (2826, "GB", "United Kingdom"),
    (2276, "DE", "Germany"),
    (2250, "FR", "France"),
    (2724, "ES", "Spain"),
    (2380, "IT", "Italy"),
    (2528, "NL", "Netherlands"),
    (2356, "IN", "India"),
    (2392, "JP", "Japan"),
    (2702, "SG", "Singapore"),
    (2360, "ID", "Indonesia"),
    (2458, "MY", "Malaysia"),
    (2784, "AE", "United Arab Emirates"),
    (2682, "SA", "Saudi Arabia"),
    (2792, "TR", "Turkey"),
    (2710, "ZA", "South Africa"),
    (2566, "NG", "Nigeria"),
    (2818, "EG", "Egypt"),
    (2036, "AU", "Australia"),
    (2554, "NZ", "New Zealand"),
]


def _fetch_country_overview(target: str, location_code: int, alpha2: str) -> tuple[str, dict | None]:
    """Single-country task. Returns (alpha2, metrics) or (alpha2, None) on miss/error."""
    try:
        body = _post(
            "/dataforseo_labs/google/domain_rank_overview/live",
            [{"target": target, "location_code": location_code, "language_code": "en"}],
        )
    except (DataForSEOError, requests.RequestException) as exc:
        logger.debug("geo overview failed for %s/%s: %s", target, alpha2, exc)
        return alpha2, None

    for task in body.get("tasks") or []:
        for result in task.get("result") or []:
            items = result.get("items") or []
            if not items:
                continue
            metrics = (items[0].get("metrics") or {}).get("organic") or {}
            traffic = int(metrics.get("etv") or 0)
            keywords = int(metrics.get("count") or 0)
            value = float(metrics.get("estimated_paid_traffic_cost") or 0.0)
            if traffic == 0 and keywords == 0:
                return alpha2, None
            return alpha2, {
                "organic_traffic": traffic,
                "organic_keywords": keywords,
                "organic_value_usd": value,
            }
    return alpha2, None


def fetch_domain_geo_distribution(domain: str) -> dict[str, dict]:
    """
    Per-country estimated organic traffic for a domain across the curated
    GEO_COUNTRIES list. The Labs API accepts only one task per POST, so we
    parallelize 8 at a time — ~3s total for the 24-country sweep.

    Returns {alpha2: {organic_traffic, organic_keywords, organic_value_usd}}.
    Countries with no data are omitted (so the map paints only true coverage,
    not fake every region).
    """
    from concurrent.futures import ThreadPoolExecutor

    target = _normalize_target(domain)
    if not target:
        return {}

    out: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(_fetch_country_overview, target, loc, alpha2) for loc, alpha2, _name in GEO_COUNTRIES
        ]
        for fut in futures:
            alpha2, metrics = fut.result()
            if metrics:
                out[alpha2] = metrics
    return out


def fetch_relevant_pages(domain: str, *, limit: int = 20, location_code: int = 2840) -> list[dict]:
    """
    DataForSEO Labs — Relevant Pages (top organic pages for a domain).

    Returns up to ``limit`` pages ordered by organic traffic. Each item:
    {url, organic_traffic, organic_keywords, value_usd}.
    """
    target = _normalize_target(domain)
    if not target:
        return []
    body = _post(
        "/dataforseo_labs/google/relevant_pages/live",
        [
            {
                "target": target,
                "location_code": location_code,
                "language_code": "en",
                "limit": min(max(limit, 1), 100),
                "order_by": ["metrics.organic.etv,desc"],
            }
        ],
    )
    out: list[dict] = []
    for item in _first_result(body).get("items") or []:
        metrics = (item.get("metrics") or {}).get("organic") or {}
        out.append(
            {
                "url": item.get("page_address") or "",
                "organic_traffic": int(metrics.get("etv") or 0),
                "organic_keywords": int(metrics.get("count") or 0),
                "value_usd": float(metrics.get("estimated_paid_traffic_cost") or 0.0),
            }
        )
    return out


# ── Backlink profile (the customer Backlinks > Profile tab) ─────────────────
# Ranks are asked on DataForSEO's 0-100 scale so they read as "authority of 100".
PROFILE_RANK_SCALE = "one_hundred"
PROFILE_TABLE_ENDPOINTS = {
    "domains": ("/backlinks/referring_domains/live", ["rank,desc"]),
    "links": ("/backlinks/backlinks/live", ["rank,desc"]),
    "pages": ("/backlinks/domain_pages/live", ["page_summary.referring_domains,desc"]),
}


def _demo() -> bool:
    """Local development only: serve made-up backlink data instead of paid calls."""
    return bool(settings.DEBUG and getattr(settings, "DATAFORSEO_DEMO", False))


def fetch_backlink_summary(domain: str) -> dict:
    """Headline backlink numbers for one domain (subdomains included)."""
    if _demo():
        from . import dataforseo_demo

        return dataforseo_demo.summary(_normalize_target(domain))
    body = _post(
        "/backlinks/summary/live",
        [
            {
                "target": _normalize_target(domain),
                "include_subdomains": True,
                "rank_scale": PROFILE_RANK_SCALE,
            }
        ],
    )
    return _first_result(body)


def fetch_backlink_history(domain: str, date_from: str) -> list[dict]:
    """Monthly totals (and new/lost counts) for one domain since ``date_from`` (yyyy-mm-dd)."""
    if _demo():
        from . import dataforseo_demo

        return dataforseo_demo.history(_normalize_target(domain))
    body = _post(
        "/backlinks/history/live",
        [{"target": _normalize_target(domain), "date_from": date_from, "rank_scale": PROFILE_RANK_SCALE}],
    )
    return _extract_items(body)


def fetch_backlink_table(domain: str, kind: str, *, limit: int = 100) -> tuple[list[dict], int]:
    """One of the profile's tables: referring ``domains``, ``links`` or top ``pages``.

    Returns (items, total_count). ``kind`` must be a key of PROFILE_TABLE_ENDPOINTS.
    """
    path, order_by = PROFILE_TABLE_ENDPOINTS[kind]
    body = _post(
        path,
        [
            {
                "target": _normalize_target(domain),
                "include_subdomains": True,
                "limit": limit,
                "order_by": order_by,
                "rank_scale": PROFILE_RANK_SCALE,
            }
        ],
    )
    result = _first_result(body)
    return list(result.get("items") or []), int(result.get("total_count") or 0)


# The Backlinks explorer pages (Backlinks, Anchors, Referring domains, Indexed pages).
EXPLORER_ENDPOINTS: dict[str, str] = {
    "backlinks": "/backlinks/backlinks/live",
    "anchors": "/backlinks/anchors/live",
    "domains": "/backlinks/referring_domains/live",
    "pages": "/backlinks/domain_pages/live",
}


def fetch_backlink_rows(domain: str, section: str, query: dict) -> tuple[list[dict], int]:
    """One page of an explorer section. ``query`` holds already-validated DataForSEO
    task fields (filters, order_by, limit, offset, mode, backlinks_status_type).

    Returns (items, total_count)."""
    task = {
        "target": _normalize_target(domain),
        "include_subdomains": True,
        "rank_scale": PROFILE_RANK_SCALE,
        **query,
    }
    if _demo():
        from . import dataforseo_demo

        return dataforseo_demo.rows(task["target"], EXPLORER_ENDPOINTS[section], task)
    body = _post(EXPLORER_ENDPOINTS[section], [task])
    result = _first_result(body)
    return list(result.get("items") or []), int(result.get("total_count") or 0)


def fetch_referring_domain_count(domain: str, filters: list) -> int:
    """How many referring domains match ``filters`` (one cheap call: limit 1, read the total)."""
    _, total = fetch_backlink_rows(domain, "domains", {"filters": filters, "limit": 1})
    return total


def fetch_domain_intersection(targets: list[str], exclude: list[str], *, limit: int = 20) -> list[dict]:
    """Referring domains that link to the ``targets`` but to none of ``exclude``."""
    task = {
        "targets": {str(i + 1): _normalize_target(t) for i, t in enumerate(targets)},
        "exclude_targets": [_normalize_target(e) for e in exclude],
        # "partial": linked from at least one target. The default ("all") asks for sites
        # linking to every target at once, which is empty for most competitor sets.
        "intersection_mode": "partial",
        "include_subdomains": True,
        "limit": limit,
        "order_by": ["1.rank,desc"],
        "rank_scale": PROFILE_RANK_SCALE,
    }
    if _demo():
        from . import dataforseo_demo

        return dataforseo_demo.intersection(list(task["targets"].values()), task["exclude_targets"])
    body = _post("/backlinks/domain_intersection/live", [task])
    return list(_first_result(body).get("items") or [])
