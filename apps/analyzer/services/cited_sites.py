"""The first-visit popup: which third-party sites AI cited instead of naming the brand.

A short view of Citation Gaps, split by whether we sell a placement there. It
only reads saved answers (no searches, no model calls), so it is cheap to show.
"""

from __future__ import annotations

from . import backlink_requests, marketplace
from .citation_gaps import CitationGap, collect_gaps

# Enough for the popup's diagram and lists; Citation Gaps holds the rest.
SHOWN = 4


def _own_site_cited(run) -> bool:
    from apps.analyzer.models import PromptCitation

    return PromptCitation.objects.filter(
        prompt_result__prompt_track__analysis_run=run,
        prompt_result__prompt_track__deleted_at__isnull=True,
        is_brand=True,
    ).exists()


def _first_analysis(run) -> bool:
    """True while the brand has finished exactly one analysis, this one."""
    from apps.analyzer.models import AnalysisRun

    done = AnalysisRun.objects.filter(
        organization_id=run.organization_id, status=AnalysisRun.Status.COMPLETE
    ).values_list("id", flat=True)[:2]
    return run.organization_id is not None and list(done) == [run.id]


def _site(gap: CitationGap) -> dict:
    return {"domain": gap.domain, "prompts": gap.prompts_won, "engines": gap.engines}


def _group(gaps: list[CitationGap]) -> dict:
    return {"count": len(gaps), "sites": [_site(g) for g in gaps[:SHOWN]]}


def placeable_gaps(run) -> list[CitationGap]:
    """Cited sites the brand could get on: no shops, and not a competitor's own site."""
    listed = collect_gaps(run)
    domains = [g.domain for g in listed]
    shops = backlink_requests.shops(domains) - set(marketplace.offers_for(domains))
    return [g for g in listed if not g.is_competitor and g.domain not in shops]


def summary(run) -> dict:
    """The sites split into those we sell and those we could ask for, most used first."""
    gaps = placeable_gaps(run)
    for_sale = marketplace.offers_for([g.domain for g in gaps])
    return {
        "first_analysis": _first_analysis(run),
        "total": len(gaps),
        "own_site_cited": _own_site_cited(run),
        "top": [_site(g) for g in gaps[:SHOWN]],
        "available": _group([g for g in gaps if g.domain in for_sale]),
        "on_request": _group([g for g in gaps if g.domain not in for_sale]),
    }
