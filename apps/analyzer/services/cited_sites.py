"""The first-visit popup: which third-party sites AI cited instead of naming the brand.

A short view of Citation Gaps, with only what we can really get: cited sites we sell, similar
ones we sell for cited sites nobody can be placed on, and sites we can ask for. It reads saved
answers; the only model calls are the shared site labels, for sites nobody has seen before.
"""

from __future__ import annotations

import time

from django.core.cache import cache

from . import backlink_requests, gap_match, marketplace
from .citation_gaps import CitationGap, collect_gaps
from .domain_categories import categories_for

# Enough for the popup's diagram and lists; Citation Gaps holds the rest.
SHOWN = 4
# How long the popup waits for new sites to be labelled; after that they count as unknown.
SORTING_SECONDS = 30
SORTING_KEPT = 60 * 60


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


def _group(sites: list[dict]) -> dict:
    return {"count": len(sites), "sites": sites[:SHOWN]}


def split_gaps(listed: list[CitationGap]) -> tuple[list[CitationGap], list[CitationGap]]:
    """(the cited sites the brand could get on, the rest). We can get the ones we sell and the
    ones we can ask for; never a competitor's own site."""
    domains = [g.domain for g in listed]
    open_to_us = backlink_requests.askable(domains) | set(marketplace.offers_for(domains))
    yes = [g for g in listed if not g.is_competitor and g.domain in open_to_us]
    return yes, [g for g in listed if g not in yes]


def placeable_gaps(run) -> list[CitationGap]:
    return split_gaps(collect_gaps(run))[0]


def _sorting(run, listed: list[CitationGap]) -> bool:
    """True while new sites are still being labelled, for a short while after the first look.
    Starts the labelling, so a company's site isn't taken for one we could ask for."""
    since = time.time() - cache.get_or_set(f"cited-sites:sorting:{run.pk}", time.time, SORTING_KEPT)
    if since > SORTING_SECONDS:
        return False
    _labels, pending = categories_for(run, [g.domain for g in listed])
    return pending > 0 or any(g.match is None and not g.is_competitor for g in listed)


def _similar(blocked: list[CitationGap]) -> list[dict]:
    """A site we sell on the same topic as a cited one nobody can be placed on; each once.
    Nothing stands in for a shop."""
    shops = backlink_requests.shops([g.domain for g in blocked])
    found: dict[str, dict] = {}
    for gap in blocked:
        if gap.similar and gap.domain not in shops:
            domain = gap.similar["domain"]
            found.setdefault(domain, {**_site(gap), "domain": domain, "like": gap.domain})
    return list(found.values())


def summary(run) -> dict:
    """What we can get for the brand: ready to order (the cited site or one like it), and on
    request. Most used first."""
    listed = collect_gaps(run)
    first = _first_analysis(run)
    for_sale = marketplace.offers_for([g.domain for g in listed])
    for gap in listed:
        gap.offer = for_sale.get(gap.domain)
    if first:  # the popup is shown only then, and matching may label new sites
        gap_match.attach(run, listed)
    gaps, blocked = split_gaps(listed)
    similar = _similar(blocked)
    shown = {g.domain for g in gaps} | {s["like"] for s in similar}
    available = [_site(g) for g in gaps if g.offer] + similar
    on_request = [_site(g) for g in gaps if not g.offer]
    return {
        "first_analysis": first,
        "sorting": first and _sorting(run, listed),
        "total": len(available) + len(on_request),
        "own_site_cited": _own_site_cited(run),
        "top": [_site(g) for g in listed if g.domain in shown][:SHOWN],
        "available": _group(available),
        "on_request": _group(on_request),
    }
