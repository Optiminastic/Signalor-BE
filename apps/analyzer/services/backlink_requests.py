"""Request backlink: ask us to get the brand onto a cited site we don't sell yet.

Asking is free. Staff list the site in the marketplace when they can get it, and the
customer pays only by ordering it there.
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.analyzer.models import DomainCategory

from . import marketplace
from .domain_categories import categorise

Category = DomainCategory.Category
MONTHLY_LIMIT = 5


class RequestError(ValueError):
    """A request we can't take; the message is written for the customer."""


# The kinds of site we can be asked to get a brand onto. Company sites, review platforms,
# shops, video, social media, directories and reference works are cited too, but nobody can
# place a backlink there.
_ASKABLE = frozenset({Category.NEWS, Category.BLOGS, Category.FORUMS})
# Social media is out, except LinkedIn: its articles and groups work like a forum.
_ASKABLE_SITES = ("linkedin.com",)


def shops(domains: list[str]) -> set[str]:
    """Online shops and app stores."""
    labels, _pending = categorise(list(domains), set(), frozenset())
    return {d for d in domains if labels.get(d) == Category.MARKETPLACES}


def askable(domains: list[str]) -> set[str]:
    """The sites a backlink can be requested on. One whose type isn't known yet counts too."""
    labels, _pending = categorise(list(domains), set(), frozenset())
    return {
        d
        for d in domains
        if labels.get(d) is None
        or labels[d] in _ASKABLE
        or any(d == site or d.endswith(f".{site}") for site in _ASKABLE_SITES)
    }


def _this_month(org):
    start = timezone.localtime().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return org.backlink_requests.filter(created_at__gte=start)


def allowance(org) -> dict:
    return {"limit": MONTHLY_LIMIT, "used": _this_month(org).count() if org else 0}


def attach(org, gaps: list) -> None:
    """Put each gap's request, or whether it can be requested, on the gap."""
    if org is None or not gaps:
        return
    domains = [g.domain for g in gaps]
    stored = dict(org.backlink_requests.filter(domain__in=domains).values_list("domain", "status"))
    can_ask = askable(domains)
    for gap in gaps:
        gap.request = stored.get(gap.domain)
        gap.can_request = gap.domain in can_ask and not (
            gap.request or gap.offer or gap.is_competitor or gap.status == "live"
        )


def _requestable_gap(run, domain: str):
    from .citation_gaps import collect_gaps

    gap = next((g for g in collect_gaps(run) if g.domain == domain), None)
    if gap is None:
        raise RequestError("This site isn't in your citation gaps any more.")
    if gap.is_competitor or not askable([domain]):
        raise RequestError("Backlinks can't be placed on this site.")
    if marketplace.offers_for([domain]):
        raise RequestError("This site is already in the Marketplace.")
    return gap


def create(run, domain, *, requested_by: str) -> dict:
    """Record the request. Asking twice for the same site keeps the first one."""
    from apps.analyzer.models import BacklinkRequest
    from apps.organizations.models import Organization

    if run.organization_id is None or not isinstance(domain, str):
        raise RequestError("Choose a site to request.")
    gap = _requestable_gap(run, marketplace.bare_domain(domain))
    with transaction.atomic():
        # Locked, so two clicks at once can't both take the last request of the month.
        org = Organization.objects.select_for_update().get(pk=run.organization_id)
        existing = org.backlink_requests.filter(domain=gap.domain).first()
        if existing is None:
            if _this_month(org).count() >= MONTHLY_LIMIT:
                raise RequestError(f"You've used all {MONTHLY_LIMIT} requests this month.")
            existing = BacklinkRequest.objects.create(
                organization=org, domain=gap.domain, requested_by=requested_by, prompts=gap.prompts_won
            )
        return {"domain": gap.domain, "request": existing.status, "requests": allowance(org)}


def cancel(run, domain: str) -> dict:
    """Take back a request nobody has started on; it no longer counts for the month."""
    from apps.analyzer.models import BacklinkRequest

    org = run.organization
    clean = marketplace.bare_domain(domain)
    deleted = 0
    if org is not None:
        deleted, _ = org.backlink_requests.filter(domain=clean, status=BacklinkRequest.Status.NEW).delete()
    if not deleted:
        raise RequestError("This request can't be cancelled any more.")
    return {"domain": clean, "request": None, "requests": allowance(org)}
