"""Page types, and whether a page's structured data is the right one, complete and true. Pure."""

from __future__ import annotations

import re
from urllib.parse import urlparse

HOME, PRODUCT, ARTICLE, FAQ, LISTING, ABOUT, CONTACT, OTHER = (
    "home product article faq listing about contact other".split()
)
_PATHS = (
    (PRODUCT, r"/(products?|services?|shop|item|pricing|plans|solutions?)/[^/]+|/pricing"),
    (ARTICLE, r"/(blogs?|articles?|news|guides?|posts?|resources)/.+"),
    (FAQ, r"/faqs?\b"),
    (LISTING, r"/(collections?|category|categories|products?|shop|services?|blogs?|articles?|news)\b"),
    (ABOUT, r"/(about|our-story|company|team)\b|/about"),
    (CONTACT, r"/contact"),
)
_BUSINESS = ("Organization", "Business", "Store", "Corporation", "WebSite")
# Markup that fits each kind of page. Kinds not listed have no expected markup.
FITTING = {
    HOME: _BUSINESS,
    PRODUCT: ("Product", "ProductGroup", "Service", "Offer", "SoftwareApplication", "Course"),
    ARTICLE: ("Article", "BlogPosting"),
    FAQ: ("FAQPage",),
    LISTING: ("CollectionPage", "ItemList", "BreadcrumbList", "ProductGroup", "Blog"),
    ABOUT: ("AboutPage", *_BUSINESS),
    CONTACT: ("ContactPage", "LocalBusiness", "Organization", "Store"),
}
MAX_FACTS = 12


def page_kind(url: str, og_type: str = "") -> str:
    path = urlparse(url).path.rstrip("/").lower()
    if not path:
        return HOME
    for kind, pattern in _PATHS:
        if re.search(pattern, path):
            return kind
    if "product" in og_type:
        return PRODUCT
    return ARTICLE if og_type == "article" else OTHER


def fits(kind: str, types: list[str]) -> bool | None:
    """Does the page carry markup made for this kind of page? None when none is expected."""
    if kind not in FITTING:
        return None
    return any(t.endswith(name) for t in types for name in FITTING[kind])


def completeness(details: dict) -> float | None:
    """How filled in the page's markup is, 0 to 1."""
    values = [v.get("completeness") for v in (details.get("completeness") or {}).values()]
    known = [v for v in values if isinstance(v, (int, float))]
    return sum(known) / len(known) / 100 if known else None


def _listed(value: object) -> list:
    return value if isinstance(value, list) else [value] if value else []


def _stated(objects: list[dict]) -> list[str]:
    """Names, prices and questions the markup states: all of them should be on the page."""
    out: list[str] = []
    for obj in objects:
        kinds = [str(k) for k in _listed(obj.get("@type"))]
        if any(k in ("Product", "ProductGroup", "Service") for k in kinds):
            out.append(str(obj.get("name") or ""))
            for offer in _listed(obj.get("offers")):
                if isinstance(offer, dict):
                    out.append(str(offer.get("price") or offer.get("lowPrice") or ""))
        if "FAQPage" in kinds:
            out += [str(q.get("name") or "") for q in _listed(obj.get("mainEntity")) if isinstance(q, dict)]
    return [t for t in dict.fromkeys(s.strip() for s in out) if t][:MAX_FACTS]


def _flat(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower().replace(",", "")))


def matches_page(objects: list[dict], text: str) -> float | None:
    """Share of what the markup states that a reader also sees. None when it states nothing."""
    stated = _stated(objects)
    if not stated:
        return None
    page = f" {_flat(text)} "
    seen = 0
    for fact in stated:
        whole = re.fullmatch(r"(\d+)(\.\d+)?", fact.replace(",", ""))  # 499.00 is shown as 499
        seen += f" {whole.group(1) if whole else _flat(fact)} " in page
    return seen / len(stated)
