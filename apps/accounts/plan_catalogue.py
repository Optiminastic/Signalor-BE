"""The plans a customer can choose between, as plain data.

Three kinds of account see a ladder:

- ``individual``: any email address, one brand.
- ``brand``: the same ladder as an individual, but a work email is required.
- ``agency``: many brands, work email required.

An individual and a brand are one account type in the database
(``AccountProfile.AccountType.INDIVIDUAL``) and differ only by whether the email is a
work address, so the ladder is shared and only ``requires_work_email`` differs.

This module is data only. It does not touch ``PLAN_LIMITS`` or ``Subscription.Plan``
(the stable Dodo contract); wiring a plan to a payment product is a separate step, so a
plan listed here is not yet buyable. Prices are rupees per month.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

INDIVIDUAL = "individual"
BRAND = "brand"
AGENCY = "agency"
ACCOUNT_KINDS = (INDIVIDUAL, BRAND, AGENCY)
WORK_EMAIL_KINDS = frozenset({BRAND, AGENCY})

CURRENCY = "INR"
PERIOD = "month"

CADENCE_BIWEEKLY = "biweekly"
CADENCE_WEEKLY = "weekly"
CADENCE_DAILY = "daily"


@dataclass(frozen=True)
class PlanSpec:
    """One plan. ``None`` means the sheet does not say, or that the plan has no fixed value."""

    key: str
    label: str
    price_inr: int | None  # 0 is free, None is "contact sales"
    list_price_inr: int | None = None  # the struck-through price, when there is one
    pages: int | None = None
    prompts: int | None = None
    cadence: str | None = None
    credits: int | None = None  # the monthly wallet credits the plan grants
    free_articles: int = 0
    brands: int | None = 1  # None means no fixed number

    @property
    def contact_sales(self) -> bool:
        return self.price_inr is None

    @property
    def is_free(self) -> bool:
        return self.price_inr == 0

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "price_inr": self.price_inr,
            "list_price_inr": self.list_price_inr,
            "pages": self.pages,
            "prompts": self.prompts,
            "cadence": self.cadence,
            "credits": self.credits,
            "free_articles": self.free_articles,
            "brands": self.brands,
            "is_free": self.is_free,
            "contact_sales": self.contact_sales,
        }


# Free's prompts, cadence and credits are not in the sheet yet, so they stay None
# instead of being guessed.
_FREE = PlanSpec(key="free", label="Free", price_inr=0, pages=1)
_BASIC = PlanSpec(
    key="basic",
    label="Basic",
    price_inr=2_500,
    pages=5,
    prompts=10,
    cadence=CADENCE_BIWEEKLY,
    credits=500,
    free_articles=1,
)
_PLUS = PlanSpec(
    key="plus",
    label="Plus",
    price_inr=10_000,
    list_price_inr=12_500,
    pages=25,
    prompts=20,
    cadence=CADENCE_WEEKLY,
    credits=3_000,
)
_MAX = PlanSpec(
    key="max",
    label="Max",
    price_inr=250_000,
    list_price_inr=500_000,
    pages=1_000,
    prompts=50,
    cadence=CADENCE_DAILY,
    credits=50_000,
)

LADDER = (_FREE, _BASIC, _PLUS, _MAX)


def _agency(tier: PlanSpec, *, price_inr: int, brands: int) -> PlanSpec:
    """An agency plan: the same per-brand limits as the matching ladder tier, for several brands.

    The sheet gives only the price and the brand count for agencies, so the per-brand
    limits are assumed to match the same tier. Change them here if that is wrong.
    """
    return replace(
        tier,
        key=f"agency_{tier.key}",
        label=tier.label,
        price_inr=price_inr,
        list_price_inr=None,
        brands=brands,
    )


AGENCY_PLANS = (
    _agency(_BASIC, price_inr=10_000, brands=3),
    _agency(_PLUS, price_inr=25_000, brands=5),
    PlanSpec(key="agency_custom", label="Custom", price_inr=None, brands=None),
)


def requires_work_email(kind: str) -> bool:
    return kind in WORK_EMAIL_KINDS


def plans_for(kind: str) -> tuple[PlanSpec, ...]:
    """The plans shown to this kind of account."""
    if kind == AGENCY:
        return AGENCY_PLANS
    if kind in (INDIVIDUAL, BRAND):
        return LADDER
    raise ValueError(f"Unknown account kind: {kind!r}")


def catalogue_for(kind: str) -> dict:
    """What the pricing page shows for this kind of account."""
    return {
        "kind": kind,
        "requires_work_email": requires_work_email(kind),
        "currency": CURRENCY,
        "period": PERIOD,
        "plans": [plan.to_dict() for plan in plans_for(kind)],
    }
