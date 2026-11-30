"""Read one product page: its Product structured data (JSON-LD) and what the page
itself shows. Pure: HTML in, facts out."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

_SPACE = re.compile(r"\s+")
_NUMBER = re.compile(r"\d+(?:[.,]\d{1,2})?")


@dataclass
class ProductFacts:
    has_schema: bool = False
    name: str = ""
    description: str = ""
    images: int = 0
    images_missing_alt: int = 0
    brand: bool = False
    sku_or_gtin: bool = False
    price: str = ""
    currency: str = ""
    availability: str = ""
    rating: bool = False
    shipping_or_returns: bool = False
    price_on_page: bool = False
    title: str = ""
    h1: bool = False
    meta_description: bool = False
    canonical: bool = False
    noindex: bool = False

    @property
    def description_hash(self) -> str:
        text = _SPACE.sub(" ", self.description).strip().lower()
        return hashlib.sha256(text.encode()).hexdigest()[:32] if len(text) >= 40 else ""


def _types(node: dict) -> list[str]:
    t = node.get("@type", [])
    return [str(x).lower() for x in (t if isinstance(t, list) else [t])]


def _walk(data) -> list[dict]:
    """Every object in a JSON-LD document, following @graph and nested lists."""
    found: list[dict] = []
    stack = [data]
    while stack:
        item = stack.pop()
        if isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            found.append(item)
            stack.extend(v for v in item.values() if isinstance(v, (list, dict)))
    return found


def find_product(soup: BeautifulSoup) -> dict | None:
    """The first Product object in the page's JSON-LD; invalid scripts are ignored."""
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except ValueError:
            continue
        for node in _walk(data):
            if "product" in _types(node):
                return node
    return None


def _first(value):
    return value[0] if isinstance(value, list) and value else value


def _offer(product: dict) -> dict:
    offer = _first(product.get("offers")) or {}
    return offer if isinstance(offer, dict) else {}


def _text(value) -> str:
    value = _first(value)
    if isinstance(value, dict):
        value = value.get("name") or value.get("@id") or ""
    return str(value or "").strip()


def _apply_schema(facts: ProductFacts, product: dict) -> None:
    offer = _offer(product)
    images = product.get("image")
    facts.has_schema = True
    facts.name = _text(product.get("name"))
    facts.description = _text(product.get("description"))
    facts.images = len(images) if isinstance(images, list) else int(bool(images))
    facts.brand = bool(_text(product.get("brand")))
    facts.sku_or_gtin = any(
        product.get(k) for k in ("sku", "gtin", "gtin8", "gtin12", "gtin13", "gtin14", "mpn")
    )
    facts.price = str(offer.get("price") or offer.get("lowPrice") or "").strip()
    facts.currency = str(offer.get("priceCurrency") or "").strip()
    facts.availability = _text(offer.get("availability")).rsplit("/", 1)[-1]
    facts.rating = bool(product.get("aggregateRating") or product.get("review"))
    # Declaring them is what counts; their contents vary too much to judge.
    facts.shipping_or_returns = "shippingDetails" in offer or "hasMerchantReturnPolicy" in offer


def _price_shown(price: str, page_text: str) -> bool:
    """Whether the schema's price appears in the visible text ("49.99" vs "£49.99")."""
    try:
        target = round(float(price.replace(",", ".")), 2)
    except ValueError:
        return False
    return any(abs(float(n.replace(",", ".")) - target) < 0.005 for n in _NUMBER.findall(page_text))


def _apply_html(facts: ProductFacts, soup: BeautifulSoup) -> None:
    title = soup.find("title")
    facts.title = (title.get_text(strip=True) if title else "")[:300]
    facts.h1 = soup.find("h1") is not None
    facts.meta_description = soup.find("meta", attrs={"name": re.compile("^description$", re.I)}) is not None
    facts.canonical = soup.find("link", rel=lambda v: v and "canonical" in v) is not None
    robots = soup.find("meta", attrs={"name": re.compile("^robots$", re.I)})
    facts.noindex = bool(robots and "noindex" in (robots.get("content") or "").lower())
    imgs = soup.find_all("img")
    facts.images_missing_alt = sum(1 for i in imgs if not (i.get("alt") or "").strip())
    facts.images = max(facts.images, len(imgs))
    if not facts.description:
        meta = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
        facts.description = (meta.get("content") or "").strip() if meta else ""


def parse_product_page(html: str) -> ProductFacts:
    soup = BeautifulSoup(html or "", "html.parser")
    facts = ProductFacts()
    product = find_product(soup)
    if product:
        _apply_schema(facts, product)
    _apply_html(facts, soup)
    for s in soup(["script", "style", "noscript"]):
        s.decompose()
    facts.price_on_page = bool(facts.price) and _price_shown(facts.price, soup.get_text(" "))
    return facts
