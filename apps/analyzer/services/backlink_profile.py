"""The Backlinks > Profile tab: who links to the brand (or a competitor) and how that changed.

Reads DataForSEO's Backlinks API through ``apps.integrations.services.dataforseo`` and
keeps each answer for a day in ``BacklinkProfileCache``, keyed by domain and section,
so reopening the tab or switching between the brand and its competitors is free after
the first look. Every number is passed through as DataForSEO reports it; ranks are on
its 0-100 scale ("authority of 100").

The view decides *which* domains a caller may look at (the brand and its tracked
competitors); this module only fetches, shapes and caches.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.utils import timezone

from apps.integrations.services import dataforseo

from ..models import AnalysisRun, BacklinkProfileCache

CACHE_TTL = timedelta(hours=24)
HISTORY_MONTHS = 12
TABLE_KINDS = ("domains", "links", "pages")
TABLE_LIMIT = 100


def bare_domain(url: str) -> str:
    """``https://www.Brand.com/x`` -> ``brand.com`` (DataForSEO's target form)."""
    return dataforseo._normalize_target(url)


def profile_domains(run: AnalysisRun) -> list[dict]:
    """The domains this brand may look up: itself first, then each tracked competitor."""
    out: list[dict] = []
    seen: set[str] = set()
    brand = bare_domain(run.url)
    if brand:
        out.append({"domain": brand, "name": run.brand_name or brand, "is_brand": True})
        seen.add(brand)
    for name, url in run.competitors.values_list("name", "url"):
        d = bare_domain(url)
        if d and d not in seen:
            out.append({"domain": d, "name": name or d, "is_brand": False})
            seen.add(d)
    return out


def _cached(domain: str, section: str, fetch) -> tuple[object, str]:
    """(payload, fetched_at ISO) from the cache when fresh, else from ``fetch()``."""
    row = BacklinkProfileCache.objects.filter(domain=domain, section=section).first()
    now = timezone.now()
    if row and now - row.fetched_at < CACHE_TTL:
        return row.payload, row.fetched_at.isoformat()
    payload = fetch()
    BacklinkProfileCache.objects.update_or_create(
        domain=domain, section=section, defaults={"payload": payload, "fetched_at": now}
    )
    return payload, now.isoformat()


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def shape_summary(raw: dict) -> dict:
    info = raw.get("info") or {}
    return {
        "referring_domains": _int(raw.get("referring_domains")),
        "backlinks": _int(raw.get("backlinks")),
        "authority": _int(raw.get("rank")),
        "link_spam_score": _int(raw.get("backlinks_spam_score")),
        "linking_pages": _int(raw.get("referring_pages")),
        "broken_links": _int(raw.get("broken_backlinks")),
        "broken_pages": _int(raw.get("broken_pages")),
        "site_spam_score": _int(info.get("target_spam_score")),
        "referring_ips": _int(raw.get("referring_ips")),
        "link_types": _counts(raw.get("referring_links_types"), ("anchor", "image")),
        "link_attributes": _counts(raw.get("referring_links_attributes"), ("nofollow", "sponsored", "ugc")),
    }


def _counts(raw, keys: tuple[str, ...]) -> dict[str, int]:
    """Pick named counts from a DataForSEO breakdown, 0 where missing."""
    raw = raw if isinstance(raw, dict) else {}
    return {k: _int(raw.get(k)) for k in keys}


def shape_history(items: list[dict]) -> list[dict]:
    """One row per month, oldest first: totals for the growth chart, new/lost for won-and-lost."""
    rows = [
        {
            "month": (item.get("date") or "")[:7],
            "referring_domains": _int(item.get("referring_domains")),
            "backlinks": _int(item.get("backlinks")),
            "authority": _int(item.get("rank")),
            "new_backlinks": _int(item.get("new_backlinks")),
            "lost_backlinks": _int(item.get("lost_backlinks")),
            "new_domains": _int(item.get("new_referring_domains")),
            "lost_domains": _int(item.get("lost_referring_domains")),
        }
        for item in items
        if item.get("date")
    ]
    return sorted(rows, key=lambda r: r["month"])[-HISTORY_MONTHS:]


def _date(value) -> str | None:
    return (value or "")[:10] or None


def shape_table_row(kind: str, item: dict) -> dict:
    if kind == "domains":
        return {
            "domain": item.get("domain") or "",
            "backlinks": _int(item.get("backlinks")),
            "linking_pages": _int(item.get("referring_pages")),
            "authority": _int(item.get("rank")),
            "spam": _int(item.get("backlinks_spam_score")),
            "first_seen": _date(item.get("first_seen")),
            "broken_links": _int(item.get("broken_backlinks")),
        }
    if kind == "links":
        return {
            "url_from": item.get("url_from") or "",
            "domain_from": item.get("domain_from") or "",
            "url_to": item.get("url_to") or "",
            "anchor": (item.get("anchor") or "").strip(),
            "dofollow": bool(item.get("dofollow")),
            "authority": _int(item.get("domain_from_rank")),
            "spam": _int(item.get("backlink_spam_score")),
            "first_seen": _date(item.get("first_seen")),
            "is_broken": bool(item.get("is_broken")),
        }
    summary = item.get("page_summary") or {}
    return {
        "page": item.get("page") or "",
        "referring_domains": _int(summary.get("referring_domains")),
        "backlinks": _int(summary.get("backlinks")),
        "authority": _int(summary.get("rank")),
        "broken_links": _int(summary.get("broken_backlinks")),
    }


def get_overview(domain: str) -> dict:
    """Headline numbers and the last 12 months for one domain."""
    summary, summary_at = _cached(
        domain, "summary2", lambda: shape_summary(dataforseo.fetch_backlink_summary(domain))
    )
    date_from = (date.today().replace(day=1) - timedelta(days=366)).isoformat()
    history, _ = _cached(
        domain,
        "history",
        lambda: shape_history(dataforseo.fetch_backlink_history(domain, date_from)),
    )
    return {"domain": domain, "summary": summary, "history": history, "updated_at": summary_at}


def get_table(domain: str, kind: str) -> dict:
    """The top ``TABLE_LIMIT`` rows of one table for one domain."""
    if kind not in TABLE_KINDS:
        raise ValueError(f"unknown table: {kind}")

    def fetch() -> dict:
        items, total = dataforseo.fetch_backlink_table(domain, kind, limit=TABLE_LIMIT)
        return {"rows": [shape_table_row(kind, i) for i in items], "total": total}

    payload, fetched_at = _cached(domain, f"table:{kind}", fetch)
    return {"domain": domain, "kind": kind, **payload, "updated_at": fetched_at}
