"""Score a product page for AI shopping (0-100) and say what to fix. Pure."""

from __future__ import annotations

from .parse import ProductFacts

READY_SCORE = 80
THIN_DESCRIPTION = 200

# Issue code -> (deduction, label, how to fix). The deductions are the whole rule.
ISSUES: dict[str, tuple[int, str, str]] = {
    "no_schema": (
        30,
        "No Product structured data",
        "Add Product JSON-LD with name, image, description and offers.",
    ),
    "no_price": (12, "No price in structured data", "Add offers.price so assistants can quote the product."),
    "no_availability": (8, "No availability", "Add offers.availability (InStock, OutOfStock, PreOrder)."),
    "no_currency": (4, "No currency", "Add offers.priceCurrency, e.g. GBP."),
    "no_image": (8, "No product image", "Add at least one product image, in the page and in the schema."),
    "images_missing_alt": (4, "Images missing alt text", "Describe each product image in its alt text."),
    "thin_description": (
        10,
        "Thin description",
        "Write a description of at least 200 characters: what it is, who it's for, key specs.",
    ),
    "duplicate_description": (
        6,
        "Description copied on another product",
        "Give each product its own description.",
    ),
    "no_brand": (4, "No brand", "Add brand to the Product schema."),
    "no_identifier": (4, "No SKU or GTIN", "Add sku, and gtin13 (EAN) or mpn when you have one."),
    "no_rating": (3, "No rating or reviews", "Add aggregateRating or review when the product has reviews."),
    "no_shipping_returns": (
        3,
        "No shipping or returns info",
        "Add shippingDetails and hasMerchantReturnPolicy to the offer.",
    ),
    "price_not_on_page": (
        4,
        "Schema price isn't shown on the page",
        "Show the same price on the page as in the schema.",
    ),
    "no_h1": (2, "No H1", "Use the product name as the page's H1."),
    "no_meta_description": (2, "No meta description", "Add a meta description summarising the product."),
    "no_canonical": (2, "No canonical URL", "Add a canonical link so variants don't split signals."),
    "noindex": (10, "Page is set to noindex", "Remove noindex so search and AI engines can show it."),
    "ai_blocked": (10, "AI crawlers blocked", "Allow GPTBot, ClaudeBot and PerplexityBot in robots.txt."),
}


def _schema_issues(f: ProductFacts) -> list[str]:
    if not f.has_schema:
        return ["no_schema"]
    checks = {
        "no_price": not f.price,
        "no_availability": not f.availability,
        "no_currency": not f.currency,
        "no_brand": not f.brand,
        "no_identifier": not f.sku_or_gtin,
        "no_rating": not f.rating,
        "no_shipping_returns": not f.shipping_or_returns,
        "price_not_on_page": bool(f.price) and not f.price_on_page,
    }
    return [code for code, failed in checks.items() if failed]


def _page_issues(f: ProductFacts, ai_blocked: bool) -> list[str]:
    checks = {
        "no_image": f.images == 0,
        "images_missing_alt": f.images_missing_alt > 0,
        "thin_description": len(f.description) < THIN_DESCRIPTION,
        "no_h1": not f.h1,
        "no_meta_description": not f.meta_description,
        "no_canonical": not f.canonical,
        "noindex": f.noindex,
        "ai_blocked": ai_blocked,
    }
    return [code for code, failed in checks.items() if failed]


def issues_for(facts: ProductFacts, *, ai_blocked: bool, duplicate: bool) -> list[str]:
    found = _schema_issues(facts) + _page_issues(facts, ai_blocked)
    return [*found, "duplicate_description"] if duplicate else found


def score(issues: list[str]) -> int:
    return max(0, 100 - sum(ISSUES[code][0] for code in issues))


def is_ready(facts: ProductFacts, page_score: int) -> bool:
    """Ready for AI shopping: a high score, and the essentials an assistant needs."""
    return page_score >= READY_SCORE and facts.has_schema and bool(facts.price) and bool(facts.availability)
