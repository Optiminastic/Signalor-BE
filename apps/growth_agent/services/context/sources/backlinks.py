"""Backlinks: stored link counts for the brand and its competitors, and link opportunities."""

from __future__ import annotations

from collections import Counter

from apps.analyzer.models import BacklinkOpportunity, BacklinkSnapshot
from apps.analyzer.services.backlink_profile import bare_domain

from ..scope import BrandScope, Query

NOT_FETCHED = "not fetched yet (open Backlinks to load it)"


def _snapshot(domain: str) -> dict | str:
    snap = BacklinkSnapshot.objects.filter(domain=domain).order_by("-fetched_at").first()
    if snap is None:
        return NOT_FETCHED
    return {
        "referring_domains": snap.referring_domains,
        "backlinks": snap.backlinks,
        "domain_rank": snap.rank,
        "fetched": snap.fetched_at.date().isoformat(),
    }


def _opportunities(scope: BrandScope):
    return BacklinkOpportunity.objects.filter(prompt_track__analysis_run=scope.run).exclude(
        status=BacklinkOpportunity.Status.DISMISSED
    )


def _competitor_domains(scope: BrandScope, limit: int) -> list[str]:
    own = bare_domain(scope.run.url)
    domains = [bare_domain(c.url) for c in scope.run.competitors.all() if c.url]
    return [d for d in dict.fromkeys(domains) if d and d != own][:limit]


def summary(scope: BrandScope) -> dict:
    by_status = Counter(_opportunities(scope).values_list("status", flat=True))
    return {"brand": _snapshot(bare_domain(scope.run.url)), "link_opportunities": dict(by_status)}


def detail(scope: BrandScope, query: Query) -> dict:
    opportunities = _opportunities(scope).order_by("priority", "id")
    if query.focus:
        opportunities = opportunities.filter(category__iexact=query.focus) | opportunities.filter(
            name__icontains=query.focus
        )
    return {
        "brand": {"domain": bare_domain(scope.run.url), "links": _snapshot(bare_domain(scope.run.url))},
        "competitors": [
            {"domain": domain, "links": _snapshot(domain)}
            for domain in _competitor_domains(scope, query.limit)
        ],
        "link_opportunities": [
            {
                "site": o.name,
                "kind": o.category,
                "status": o.status,
                "why": o.rationale,
                "submit_url": o.submit_url,
                "live_url": o.live_url or None,
            }
            for o in opportunities[: query.limit]
        ],
    }
