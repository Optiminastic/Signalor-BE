"""The page of each product or service on the brand's own website, for the brand profile.

``collect`` lists the links on the home page that could be product pages. The model that
drafts the profile picks from that numbered list only, so it can never make up an address,
and ``resolve`` leaves out a link whose page turns out to be missing.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import requests
from pydantic import BaseModel

from ..url_guard import SSRFValidationError, guarded_session

logger = logging.getLogger("apps")

MAX_LINKS = 80
MAX_PRODUCTS = 8
MAX_NAME = 60
CHECK_TIMEOUT = 6
GONE = (404, 410)

# Addresses that usually hold products or services; these are listed first.
_PRODUCT_PATH = re.compile(r"/(collections?|products?|services?|solutions?|categor|shop|platform|features?)")
# Pages that never sell anything (a service page may use these words: /services/customer-support).
_OTHER_PAGE = re.compile(
    r"(^|[/.-])(about|blogs?|news|press|media|careers?|jobs?|contact|support|help|faqs?|login|signin|sign-in|"
    r"signup|sign-up|register|account|cart|checkout|wishlist|search|privacy|policy|policies|terms|legal|"
    r"refund|returns?|shipping|track|stores|store-locator|investors?|cookies?|sitemap|cdn-cgi)([/.-]|$)"
)
_FILE = re.compile(r"\.(pdf|jpe?g|png|webp|svg|zip|xml|mp4)$")
_VAGUE = re.compile(
    r"^(explore|shop|view|see|learn|read|know|discover|find out|buy|get|click)( (now|all|more|here|started))*$"
)


class DraftProduct(BaseModel):
    """One product as the model gives it; ``link`` is its number in the listed links, 0 for none."""

    name: str = ""
    link: int = 0


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _label(anchor, path: str) -> str:
    """The link's own words, or its address in words when they say nothing ("Shop now")."""
    text = " ".join(anchor.get_text(" ").split()) or (anchor.get("aria-label") or "").strip()
    if text and len(text) <= MAX_NAME and not _VAGUE.match(text.lower()):
        return text
    return path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").replace("_", " ")[:MAX_NAME]


def collect(soup, base_url: str) -> list[dict]:
    """Links on the page that could be a product or service page, as [{name, url}]."""
    if soup is None:
        return []
    own, likely, rest, seen = _host(base_url), [], [], set()
    for anchor in soup.find_all("a", href=True):
        try:
            url = urlparse(urljoin(base_url, anchor["href"].strip()))
        except ValueError:
            continue  # a broken address in the page
        host, path = _host(url.geturl()), url.path.rstrip("/")
        if url.scheme not in ("http", "https") or not (host == own or host.endswith(f".{own}")):
            continue
        key = f"{host}{path.lower()}"
        subdomain = host.removesuffix(own).rstrip(".")
        is_home = not path and not subdomain
        sells = bool(_PRODUCT_PATH.search(path.lower()))
        other = not sells and _OTHER_PAGE.search(f"{subdomain}{path.lower()}")
        if is_home or key in seen or other or _FILE.search(path.lower()):
            continue
        seen.add(key)
        row = {"name": _label(anchor, path) or subdomain, "url": f"{url.scheme}://{url.netloc}{path}"}
        (likely if sells else rest).append(row)
    return (likely + rest)[:MAX_LINKS]


def listed(links: list[dict]) -> str:
    """The links as the numbered list the model picks from."""
    return "\n".join(f"[{i}] {link['name']} - {link['url']}" for i, link in enumerate(links, start=1))


def _opens(url: str) -> bool:
    """False when the page is gone. A site that refuses or is slow keeps its link: it came
    from the brand's own home page, and being refused doesn't mean the page is missing."""
    try:
        with guarded_session() as session:
            with session.get(url, timeout=CHECK_TIMEOUT, stream=True) as resp:
                sent_home = not urlparse(resp.url).path.strip("/") and bool(urlparse(url).path.strip("/"))
                return resp.status_code not in GONE and not sent_home
    except SSRFValidationError:
        return False
    except requests.Timeout:
        return True
    except requests.RequestException:
        logger.info("product link did not open: %s", url)
        return False


def resolve(products: list[DraftProduct], links: list[dict]) -> dict:
    """The profile's product facts: ``products`` (names) and ``product_links`` ({name: url})."""
    picked: dict[str, str] = {}
    used: set[str] = set()
    for product in products:
        name = product.name.strip()
        if not name or name in picked or len(picked) == MAX_PRODUCTS:
            continue
        url = links[product.link - 1]["url"] if 0 < product.link <= len(links) else ""
        picked[name] = "" if url in used else url
        used.add(url)
    found = {name: url for name, url in picked.items() if url}
    with ThreadPoolExecutor(max_workers=MAX_PRODUCTS) as pool:
        opens = list(pool.map(_opens, found.values()))
    return {
        "products": list(picked),
        "product_links": {name: url for (name, url), ok in zip(found.items(), opens, strict=True) if ok},
    }
