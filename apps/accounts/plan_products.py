"""Which Dodo product sells each paid plan, in each currency.

A product id is read from the environment as ``DODO_PRODUCT_ID_<PLAN>_<CURRENCY>``, for
example ``DODO_PRODUCT_ID_PLUS_INR`` or ``DODO_PRODUCT_ID_AGENCY_BASIC_GBP``.
A plan is on sale in a currency only when that exact product id is set, so a visitor who is
shown a price in pounds is never charged in dollars, and a plan with no ids is not for sale.
Pure functions: nothing here calls Dodo.
"""

from __future__ import annotations

import os

from . import plan_catalogue

CURRENCIES = ("INR", "GBP", "USD")
DEFAULT_CURRENCY = "USD"
_COUNTRY_CURRENCY = {"IN": "INR", "GB": "GBP"}

# The plans with a price: everything in the ladder except Free and Custom.
PAID_PLAN_KEYS = tuple(
    plan.key for plan in (*plan_catalogue.LADDER, *plan_catalogue.AGENCY_PLANS) if plan.price_inr
)
AGENCY_PLAN_KEYS = tuple(key for key in PAID_PLAN_KEYS if key.startswith("agency_"))


def currency_for(country: str, currency: str) -> str:
    """A currency we sell in: the one asked for, else the country's, else dollars."""
    asked = (currency or "").strip().upper()
    if asked in CURRENCIES:
        return asked
    return _COUNTRY_CURRENCY.get((country or "").strip().upper(), DEFAULT_CURRENCY)


def product_id_for(plan: str, currency: str) -> str:
    """The Dodo product id for this plan and currency, or '' when it is not on sale."""
    return os.getenv(f"DODO_PRODUCT_ID_{plan.upper()}_{currency.upper()}", "").strip()


def availability() -> dict[str, list[str]]:
    """Each plan that is on sale, with the currencies it is on sale in. Never a product id."""
    found = {plan: [c for c in CURRENCIES if product_id_for(plan, c)] for plan in PAID_PLAN_KEYS}
    return {plan: currencies for plan, currencies in found.items() if currencies}
