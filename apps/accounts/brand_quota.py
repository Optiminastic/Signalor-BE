"""Brands an agency has paid for: the quantity on its Dodo subscription.

One agency subscription bills one unit per brand, so the number of brands an
agency may create is the quantity it paid for, stored as
``Subscription.brand_quota``. Everything here is pure so the rules can be tested
without Dodo.
"""

from __future__ import annotations

from typing import Any

from .models import AGENCY_MAX_PROJECTS

AGENCY_PLAN = "agency"
DEFAULT_BRAND_QUOTA = 1
# Self-serve ceiling at checkout. Larger rosters are granted by staff through the
# brand limit override, not bought from the pricing page.
MAX_BRANDS_PER_CHECKOUT = 25
BRANDS_METADATA_KEY = "brands"


def _parse_count(raw: Any) -> int | None:
    """A positive whole number from an int or digit string, otherwise None."""
    if isinstance(raw, bool):
        return None
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value >= 1 else None


def clamp_brand_quantity(raw: Any) -> int:
    """Brands requested at checkout, between 1 and ``MAX_BRANDS_PER_CHECKOUT``."""
    value = _parse_count(raw)
    if value is None:
        return DEFAULT_BRAND_QUOTA
    return min(value, MAX_BRANDS_PER_CHECKOUT)


def brands_from_payload(data: dict) -> int:
    """Brands a payment payload says were bought.

    Dodo's own ``quantity`` is what was billed, so it wins. The ``brands`` value
    we put in checkout metadata is the fallback for payloads without a quantity.
    A paid quantity is never capped at the checkout limit, only sanity-bounded.
    """
    candidates = [data.get("quantity")]
    metadata = data.get("metadata")
    if isinstance(metadata, dict):
        candidates.append(metadata.get(BRANDS_METADATA_KEY))
    for raw in candidates:
        value = _parse_count(raw)
        if value is not None:
            return min(value, AGENCY_MAX_PROJECTS)
    return DEFAULT_BRAND_QUOTA
