"""Read Google Shopping results for one product. Pure.

Field names checked against the DataForSEO sandbox (2026-11-30)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from apps.signals.mentions.market import domain_of

MIN_NAME_WORDS = 3
MAX_KEYWORD = 300
MAX_SELLERS = 10
MAX_COMPETITORS = 5
MISMATCH_RATIO = Decimal("0.01")
_NOT_ALNUM = re.compile(r"[^a-z0-9]+")


def _norm(text: str) -> str:
    return _NOT_ALNUM.sub("", (text or "").lower())


def search_keyword(product_name: str, brand_name: str) -> str:
    """The product name; short names get the brand in front so the search isn't generic."""
    name = " ".join((product_name or "").split())
    if len(name.split()) < MIN_NAME_WORDS and _norm(brand_name) not in _norm(name):
        name = f"{brand_name} {name}".strip()
    return name[:MAX_KEYWORD]


def money(value) -> Decimal | None:
    try:
        amount = Decimal(str(value).replace(",", "")) if value not in (None, "") else None
    except InvalidOperation:
        return None
    return amount if amount is not None and amount >= 0 else None


def is_brand(item: dict, domain: str, brand_name: str) -> bool:
    """A listing is the brand's when its shop domain is the brand's (or a subdomain),
    or the seller is the brand by name."""
    shop = domain_of(item.get("domain") or "")
    if domain and (shop == domain or shop.endswith(f".{domain}")):
        return True
    seller, brand = _norm(item.get("seller") or item.get("seller_name") or ""), _norm(brand_name)
    return len(brand) >= 3 and seller == brand


def _result(body: dict) -> dict:
    tasks = body.get("tasks") or [{}]
    return (tasks[0].get("result") or [{}])[0] or {}


def _organic(body: dict) -> list[dict]:
    return [i for i in _result(body).get("items") or [] if i.get("type") == "google_shopping_serp"]


@dataclass
class SearchResult:
    found: bool
    rank: int | None = None
    price: Decimal | None = None
    currency: str = ""
    rating: float | None = None
    reviews_count: int | None = None
    shopping_url: str = ""
    product_ids: dict = field(default_factory=dict)
    competitors: list[dict] = field(default_factory=list)


def _competitor(item: dict) -> dict:
    price = money(item.get("price"))
    return {
        "title": str(item.get("title") or "")[:200],
        "seller": str(item.get("seller") or "")[:120],
        "domain": domain_of(item.get("domain") or ""),
        "price": str(price) if price is not None else "",
        "currency": str(item.get("currency") or "")[:3],
    }


def read_search(body: dict, *, domain: str, brand_name: str) -> SearchResult:
    """The brand's best-ranked organic listing, or the top competing listings."""
    items = _organic(body)
    mine = next(
        (
            i
            for i in sorted(items, key=lambda i: i.get("rank_group") or 999)
            if is_brand(i, domain, brand_name)
        ),
        None,
    )
    if mine is None:
        return SearchResult(found=False, competitors=[_competitor(i) for i in items[:MAX_COMPETITORS]])
    rating = mine.get("product_rating") or {}
    return SearchResult(
        found=True,
        rank=mine.get("rank_group"),
        price=money(mine.get("price")),
        currency=str(mine.get("currency") or "")[:3],
        rating=rating.get("value"),
        reviews_count=mine.get("reviews_count")
        if mine.get("reviews_count") is not None
        else rating.get("votes_count"),
        shopping_url=str(mine.get("shopping_url") or "")[:2048],
        product_ids={k: mine[k] for k in ("product_id", "data_docid", "gid") if mine.get(k)},
    )


def price_mismatch(google: Decimal | None, google_currency: str, page_price: str, page_currency: str) -> bool:
    """Google shows a different price from the page (more than 1%), same currency only."""
    page = money(page_price)
    if google is None or not page or (page_currency and google_currency and page_currency != google_currency):
        return False
    return abs(google - page) / page > MISMATCH_RATIO


def _seller(item: dict) -> dict:
    total = money(item.get("total_price")) or money(item.get("base_price"))
    return {
        "name": str(item.get("seller_name") or item.get("title") or "")[:120],
        "domain": domain_of(item.get("domain") or ""),
        "total_price": str(total) if total is not None else "",
        "shipping": str(money(item.get("shipping_price")) or ""),
        "currency": str(item.get("currency") or "")[:3],
        "availability": str(item.get("product_availability") or "")[:60],
    }


@dataclass
class SellersResult:
    sellers: list[dict]
    cheapest_other: Decimal | None
    is_cheapest: bool | None


def read_sellers(
    body: dict, *, domain: str, brand_name: str, our_price: Decimal | None, currency: str
) -> SellersResult:
    """Other shops selling the same product, cheapest first, compared in one currency."""
    items = [i for i in _result(body).get("items") or [] if i.get("type") in ("shops_list", "buy_on_google")]
    ours = next((i for i in items if is_brand(i, domain, brand_name)), None)
    our_total = (money(ours.get("total_price")) if ours else None) or our_price
    others = [_seller(i) for i in items if i is not ours]
    others.sort(key=lambda s: money(s["total_price"]) if s["total_price"] else Decimal("Infinity"))
    comparable = [
        money(s["total_price"])
        for s in others
        if s["total_price"] and (not currency or s["currency"] == currency)
    ]
    cheapest = min(comparable) if comparable else None
    is_cheapest = None if cheapest is None or our_total is None else our_total <= cheapest
    return SellersResult(others[:MAX_SELLERS], cheapest, is_cheapest)
