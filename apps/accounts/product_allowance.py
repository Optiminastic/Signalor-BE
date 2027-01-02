"""How many products and services a brand profile gets on each plan.

``found`` is how many we look for on the brand's website. ``max`` is the most the owner may
keep: None means they can add more of their own. An account without a plan, which is most
people during onboarding, gets the first plan of its kind.
"""

from __future__ import annotations

from typing import TypedDict

from .subscription_utils import effective_plan_key, is_agency


class ProductAllowance(TypedDict):
    found: int
    max: int | None


_FIRST = ProductAllowance(found=5, max=5)
_MORE = ProductAllowance(found=8, max=None)
_MOST = ProductAllowance(found=10, max=None)

# The older plans ("starter", "pro", "business", "agency") follow the one that took their place.
_BY_PLAN = {
    "starter": _FIRST,
    "basic": _FIRST,
    "pro": _MORE,
    "plus": _MORE,
    "business": _MOST,
    "max": _MOST,
    "brand_max": _MOST,
    "agency": _MORE,
    "agency_basic": _MORE,
    "agency_plus": _MOST,
}


def product_allowance(owner_email: str | None) -> ProductAllowance:
    """The allowance of the brand owner's plan, not of whoever is looking at the brand."""
    allowance = _BY_PLAN.get(effective_plan_key(owner_email), _FIRST)
    if allowance is _FIRST and is_agency(owner_email):
        return _MORE
    return allowance
