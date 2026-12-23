"""
Program lookups, always scoped to the verified caller.

Every query that returns an organization or program goes through
``managed_organizations`` so no endpoint can forget the access filter (IDOR).

Who may use the agent for a brand:
- the brand's owner;
- an admin of the agency that owns it (the same rule as every other brand write,
  see ``apps.accounts.agency_utils.writable_owner_emails``).

An agency admin can chat, read everything and change the plan. Deciding on a
draft (approve, reject, edit, withdraw) and connecting tools stay with the
owner: ``views.GrowthBaseView`` refuses every other write from an admin unless
the view opts in.

Agency members who are not admins get the same "not found" as anyone else, so
a brand's existence is never confirmed to a caller outside it. Signalor staff
viewing a customer are authenticated as that owner, read-only (``auth``).

The owner's plan decides whether the agent is on for a brand, so a teammate
without a subscription of their own can work on their agency's brands.
"""

from __future__ import annotations

from django.db.models import Q, QuerySet

from apps.accounts.agency_utils import writable_owner_emails
from apps.organizations.models import Organization

from ..auth import owner_has_growth_access
from ..models import GrowthProgram


def owned_organizations(email: str) -> QuerySet[Organization]:
    """Brands the caller owns personally. Use ``managed_organizations`` for access checks;
    this is for creating or reusing the caller's own brand."""
    return Organization.objects.filter(owner_email__iexact=email)


def managed_owner_emails(email: str) -> list[str]:
    """Owners whose brands the caller may run the agent for, and whose plan includes it."""
    return [owner for owner in writable_owner_emails(email) if owner_has_growth_access(owner)]


def managed_organizations(email: str) -> QuerySet[Organization]:
    """Every brand the caller may use the agent for: their own, and their agencies' as an admin."""
    owners = managed_owner_emails(email)
    if not owners:
        return Organization.objects.none()
    match = Q()
    for owner in owners:
        match |= Q(owner_email__iexact=owner)
    return Organization.objects.filter(match)


def get_managed_organization(email: str, org_slug: str) -> Organization | None:
    if not org_slug:
        return None
    return managed_organizations(email).filter(slug=org_slug).first()


OWNER = "owner"
ADMIN = "admin"
VIEWER = "viewer"


def owns(email: str, org_slug: str) -> bool:
    """Whether the caller is this brand's own owner (not an agency admin acting for it)."""
    return bool(org_slug) and owned_organizations(email).filter(slug=org_slug).exists()


def access_level(principal, organization: Organization) -> str:
    """How the caller reaches this brand, for the screens: ``viewer`` (Signalor staff
    looking at a customer, read-only), ``owner``, or ``admin`` (of the owning agency)."""
    if getattr(principal, "viewer", ""):
        return VIEWER
    owner = (organization.owner_email or "").strip().lower()
    return OWNER if owner == principal.email.strip().lower() else ADMIN


def get_program(email: str, org_slug: str) -> GrowthProgram | None:
    return (
        GrowthProgram.objects.select_related("organization")
        .filter(organization__in=managed_organizations(email), organization__slug=org_slug)
        .first()
    )


def get_or_create_program(email: str, organization: Organization) -> tuple[GrowthProgram, bool]:
    """Idempotent: re-posting for the same brand returns the existing program."""
    return GrowthProgram.objects.get_or_create(
        organization=organization,
        defaults={"created_by_email": email},
    )
