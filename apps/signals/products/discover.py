"""Which of a site's URLs are product pages. Pure."""

from __future__ import annotations

import re
from urllib.parse import urlparse

MAX_PRODUCTS = 50
# When no URL looks like a product, this many sitemap URLs are fetched and only the
# ones declaring a Product are kept.
FALLBACK_SAMPLE = 30

_PRODUCT_PATH = re.compile(r"/(products?|p|item|items|shop/[^/]+)/[^/]+/?$", re.I)
_NOT_PRODUCT = re.compile(
    r"/(blog|news|articles?|guides?|help|docs|category|categories|collections|tag|tags)(/|$)", re.I
)


def looks_like_product(url: str) -> bool:
    path = urlparse(url).path
    return bool(_PRODUCT_PATH.search(path)) and not _NOT_PRODUCT.search(path)


def product_candidates(urls: list[str]) -> tuple[list[str], bool]:
    """(urls to audit, whether they matched product patterns). Without matches, a
    sample of the sitemap is returned to be filtered by its Product schema."""
    seen: set[str] = set()
    unique = [u for u in urls if not (u in seen or seen.add(u))]
    matched = [u for u in unique if looks_like_product(u)]
    if matched:
        return matched[:MAX_PRODUCTS], True
    sample = [u for u in unique if urlparse(u).path.strip("/") and not _NOT_PRODUCT.search(urlparse(u).path)]
    return sample[:FALLBACK_SAMPLE], False
