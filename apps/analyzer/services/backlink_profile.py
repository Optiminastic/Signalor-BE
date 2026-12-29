"""The Backlinks > Profile tab: who links to the brand (or a competitor) and how that changed.

Reads DataForSEO's Backlinks API through ``apps.integrations.services.dataforseo`` and
keeps each answer for a month in ``BacklinkProfileCache``, keyed by domain and section,
so reopening the tab or switching between the brand and its competitors is free after
the first look, for every brand that looks at the same domain. When DataForSEO can't
answer (down, or out of credit) the saved copy is shown however old it is.

Every number is passed through as DataForSEO reports it; ranks are on
its 0-100 scale ("authority of 100").

The view decides *which* domains a caller may look at (the brand and its tracked
competitors); this module only fetches, shapes and caches.
"""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta

import requests
from django.utils import timezone

from apps.integrations.services import dataforseo

from ..models import AnalysisRun, BacklinkCompareDomain, BacklinkProfileCache

logger = logging.getLogger("apps")

# Every lookup is paid, and backlink numbers move slowly.
CACHE_TTL = timedelta(days=30)
HISTORY_MONTHS = 12
TABLE_KINDS = ("domains", "links", "pages")
TABLE_LIMIT = 100


def bare_domain(url: str) -> str:
    """``https://www.Brand.com/x`` -> ``brand.com`` (DataForSEO's target form)."""
    return dataforseo._normalize_target(url)


def profile_domains(run: AnalysisRun) -> list[dict]:
    """The domains this brand may look up: itself, its tracked competitors, then the
    domains it added to compare against. ``source`` is brand | tracked | added."""
    out: list[dict] = []
    seen: set[str] = set()

    def add(domain: str, name: str, source: str) -> None:
        if domain and domain not in seen:
            out.append(
                {"domain": domain, "name": name or domain, "is_brand": source == "brand", "source": source}
            )
            seen.add(domain)

    add(bare_domain(run.url), run.brand_name, "brand")
    for name, url in run.competitors.values_list("name", "url"):
        add(bare_domain(url), name, "tracked")
    if run.organization_id:
        for domain in BacklinkCompareDomain.objects.filter(organization_id=run.organization_id).values_list(
            "domain", flat=True
        ):
            add(domain, domain, "added")
    return out


EMPTY_CACHE_TTL = timedelta(days=1)


def _is_empty(payload) -> bool:
    """No backlinks found: an empty answer, a table without rows or a summary of zeros."""
    if not isinstance(payload, dict) or not payload:
        return not payload
    if "referring_domains" in payload:
        return not payload["referring_domains"]
    rows = payload.get("items", payload.get("rows"))
    return rows is not None and not rows


def _cached(domain: str, section: str, fetch) -> tuple[object, str]:
    """(payload, fetched_at ISO) from the cache when fresh, else from ``fetch()``.
    An empty answer is kept only a day, so a new site isn't stuck with it for a month."""
    row = BacklinkProfileCache.objects.filter(domain=domain, section=section).first()
    now = timezone.now()
    if row and now - row.fetched_at < (EMPTY_CACHE_TTL if _is_empty(row.payload) else CACHE_TTL):
        return row.payload, row.fetched_at.isoformat()
    try:
        payload = fetch()
    except (
        dataforseo.DataForSEOError,
        dataforseo.DataForSEONotConfigured,
        requests.RequestException,
    ) as exc:
        if row is None:
            raise
        logger.warning("backlinks: showing the saved %s for %s: %s", section, domain, exc)
        return row.payload, row.fetched_at.isoformat()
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


MAX_ADDED_DOMAINS = 10
_DOMAIN = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class CompareDomainError(ValueError):
    """A domain the brand cannot add to its comparison list."""


def add_compare_domain(run: AnalysisRun, raw: str, added_by: str) -> str:
    """Save a domain to compare against for the run's brand; returns the bare domain."""
    if not run.organization_id:
        raise CompareDomainError("Save this brand before adding competitors.")
    domain = bare_domain(raw or "")
    if not _DOMAIN.match(domain):
        raise CompareDomainError("Enter a domain like example.com.")
    if domain in {d["domain"] for d in profile_domains(run)}:
        raise CompareDomainError("That domain is already in your list.")
    added = BacklinkCompareDomain.objects.filter(organization_id=run.organization_id)
    if added.count() >= MAX_ADDED_DOMAINS:
        raise CompareDomainError(f"You can add up to {MAX_ADDED_DOMAINS} domains. Remove one first.")
    BacklinkCompareDomain.objects.create(
        organization_id=run.organization_id, domain=domain, added_by=added_by
    )
    return domain


def remove_compare_domain(run: AnalysisRun, raw: str) -> bool:
    """Remove a domain the brand added (tracked competitors cannot be removed here)."""
    if not run.organization_id:
        return False
    deleted, _ = BacklinkCompareDomain.objects.filter(
        organization_id=run.organization_id, domain=bare_domain(raw or "")
    ).delete()
    return bool(deleted)
