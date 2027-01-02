"""The site's primary pages and the facts kept from each.

Pages are read one at a time and only the facts are kept: a shop page can be over a
megabyte, and this runs on a small worker."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ...pipeline.content import score_content
from ...pipeline.crawler import CrawlResult, _populate_from_html
from ...pipeline.eeat import score_eeat
from ...pipeline.schema import _extract_jsonld, _get_all_objects, score_schema
from ...site_audit.client import renderer_configured
from ..page_preview import PreviewError, fetch_html, read_page
from . import keyterms, markup
from .dates import parse_date

logger = logging.getLogger("apps")

MAX_PAGES = 10
MAX_DEPTH = 2
MAX_PER_SECTION = 3  # so a shop's products don't crowd out its other pages
PROMPT_PAGES = 3  # places kept for pages about the tracked prompts
EXCERPT_CHARS = 1800
THIN_WORDS = 200

# Pages every site links that say nothing about the brand. They still count as trust links.
UTILITY = re.compile(
    r"/(cart|checkout|account|customer|login|log-in|sign-?in|sign-?up|register|search|wishlist|policies|"
    r"privacy|terms|refund|return|shipping|cookie|track|cdn|wp-admin|wp-content|feed)[^/]*(/|$)",
    re.I,
)
FILES = re.compile(r"\.(pdf|jpe?g|png|gif|svg|webp|zip|mp4|xml|json|css|js|ico|docx?)$", re.I)
# Read first: the pages that say who the brand is and what it sells.
KEY_PAGES = re.compile(r"/(about|contact|pricing|products?|services?|solutions|features|blog|faq)", re.I)

STOPWORDS = frozenset(
    "about best does find from good great have into like most near over some that their them then there "
    "these they this what when where which will with your should could would order online buy".split()
)

PLATFORMS = {
    "YouTube": ("youtube.com", "youtu.be"),
    "LinkedIn": ("linkedin.com",),
    "Instagram": ("instagram.com",),
    "Facebook": ("facebook.com",),
    "X": ("x.com", "twitter.com"),
    "Reddit": ("reddit.com",),
    "Review sites": ("trustpilot.com", "g2.com", "capterra.com", "tripadvisor.", "yelp.com", "clutch.co"),
}
SPEC = re.compile(
    r"\b\d+(?:\.\d+)?\s?(?:mm|cm|m|inch(?:es)?|in|ft|kg|g|gm|ml|l|w|v|mah|gb|tb|mb|hz|hours?|days?|years?|%)\b",
    re.I,
)
MIN_SPECS = 3
COMPARISON = re.compile(
    r"\b(vs\.?|versus|compared (?:to|with)|comparison|alternatives?|difference between)\b", re.I
)
DATE_KEYS = ("dateModified", "datePublished")


@dataclass
class PageFacts:
    url: str
    title: str = ""
    error: str = ""
    words: int = 0
    noindex: bool = False
    h1: str = ""
    headings: list[str] = field(default_factory=list)
    excerpt: str = ""
    links: list[str] = field(default_factory=list)  # same-site pages
    profiles: list[str] = field(default_factory=list)  # platforms it links to
    trust_links: list[str] = field(default_factory=list)
    schema_types: list[str] = field(default_factory=list)
    schema_fits: bool | None = None  # the right markup for this kind of page
    schema_complete: float | None = None
    schema_true: float | None = None  # what the markup states is also visible
    schema_names: list[str] = field(default_factory=list)  # Organization / WebSite names
    content_score: float = 0.0
    eeat: dict = field(default_factory=dict)
    reviews: bool = False
    kind: str = markup.OTHER
    price: bool = False
    specs: bool = False
    compares: bool = False
    about: str = ""  # title and description, to tell what the brand does
    profile_urls: list[str] = field(default_factory=list)
    hidden: list[str] | None = None  # key terms only visible with JavaScript; None = not compared
    updated: date | None = None

    @property
    def ok(self) -> bool:
        return not self.error

    def row(self) -> dict:
        """What the page list shows."""
        issues = []
        if self.ok:
            issues = [
                text
                for text, found in (
                    ("Hidden from search (noindex)", self.noindex),
                    ("Very little text", self.words < THIN_WORDS),
                    ("No main heading", not self.h1),
                    ("No structured data", not self.schema_types),
                )
                if found
            ]
            if self.hidden:
                issues.append(f"Most AI crawlers can't see: {', '.join(self.hidden)}")
        return {
            "url": self.url,
            "title": self.title[:160],
            "words": self.words if self.ok else None,
            "loads": self.ok,
            "error": self.error,
            "issues": issues,
            "updated": self.updated.isoformat() if self.updated else None,
        }


def host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def on_platform(url: str, domains: tuple[str, ...]) -> bool:
    found = host(url)
    return any(
        found.startswith(d) or f".{d}" in found if d.endswith(".") else found == d or found.endswith(f".{d}")
        for d in domains
    )


def platforms_in(urls: list[str]) -> list[str]:
    """The platforms these addresses are on, in PLATFORMS order."""
    return [name for name, domains in PLATFORMS.items() if any(on_platform(u, domains) for u in urls)]


def _updated(soup: BeautifulSoup, objects: list[dict]) -> date | None:
    values: list[object] = [o.get(k) for o in objects for k in DATE_KEYS if o.get(k)]
    for name in ("article:modified_time", "article:published_time", "og:updated_time"):
        tag = soup.find("meta", property=name)
        if tag and tag.get("content"):
            values.append(tag["content"])
    values += [t["datetime"] for t in soup.find_all("time", attrs={"datetime": True})[:20]]
    return max((d for d in map(parse_date, values) if d), default=None)


def _same_as(objects: list[dict]) -> list[str]:
    out: list[str] = []
    for obj in objects:
        links = obj.get("sameAs") or []
        out += [str(x) for x in (links if isinstance(links, list) else [links])]
    return out


def _names(objects: list[dict]) -> list[str]:
    def is_brand(obj: dict) -> bool:
        kinds = obj.get("@type")
        kinds = kinds if isinstance(kinds, list) else [kinds]
        return any(
            str(k).endswith(("Organization", "Business", "Store", "Corporation", "Brand", "WebSite"))
            for k in kinds
        )

    return [str(o["name"]) for o in objects if is_brand(o) and isinstance(o.get("name"), str)]


def facts(
    url: str, html: str, *, brand: str = "", prompt_words: Iterable[str] = (), raw_html: str | None = None
) -> PageFacts:
    """Everything the pillars need from one page. ``raw_html`` is the page before JavaScript."""
    crawl = CrawlResult(url=url, status_code=200, is_https=url.startswith("https"))
    if not _populate_from_html(crawl, html, url) or crawl.soup is None:
        return PageFacts(url=url, error=crawl.error or "Couldn't read the page.")
    soup = crawl.soup
    objects = [o for s in _extract_jsonld(soup) if isinstance(s, dict) for o in _get_all_objects(s)]
    anchors = [(urljoin(url, a["href"]), a.get_text(" ", strip=True)) for a in soup.find_all("a", href=True)]
    robots = soup.find("meta", attrs={"name": re.compile("^robots$", re.I)})
    schema = score_schema(crawl)[1] or {}
    types = list(schema.get("types_found") or [])
    text = keyterms.visible_text(html)
    og = soup.find("meta", property="og:type")
    kind = markup.page_kind(url, str(og.get("content", "")).lower() if og else "")
    summary = soup.find("meta", attrs={"name": "description"})
    urls = [u for u, _ in anchors] + _same_as(objects)
    heading = soup.find("h1")
    raw = json.dumps(objects, default=str)
    h1 = heading.get_text(" ", strip=True) if heading else ""
    title = " ".join(soup.title.get_text().split()) if soup.title else ""
    hidden = None
    if raw_html is not None:
        hidden = keyterms.missing_terms(keyterms.key_terms(brand, h1, html, prompt_words), raw_html)
    return PageFacts(
        url=url,
        title=title,
        words=len(crawl.text.split()),
        noindex="noindex" in str(robots.get("content", "")).lower() if robots else False,
        h1=h1,
        headings=[h.get_text(" ", strip=True)[:100] for h in soup.find_all(["h1", "h2", "h3"])[:20]],
        excerpt=" ".join(crawl.text.split())[:EXCERPT_CHARS],
        links=[u.split("#")[0] for u, _ in anchors if host(u) == host(url)],
        profiles=platforms_in(urls),
        profile_urls=urls,
        trust_links=[f"{urlparse(u).path} {text}".lower()[:120] for u, text in anchors],
        schema_types=types,
        schema_fits=markup.fits(kind, types),
        schema_complete=markup.completeness(schema),
        schema_true=markup.matches_page(objects, text),
        schema_names=_names(objects),
        content_score=score_content(crawl)[0],
        eeat=(score_eeat(crawl)[1] or {}).get("checks") or {},
        reviews="AggregateRating" in raw or '"Review"' in raw,
        updated=_updated(soup, objects),
        kind=kind,
        price=bool(keyterms.PRICE.search(text)),
        specs=len(set(SPEC.findall(text))) >= MIN_SPECS or bool(soup.find("table")),
        compares=bool(COMPARISON.search(text)),
        about=f"{title} {summary.get('content', '') if summary else ''}",
        hidden=hidden,
    )


def _before_javascript(url: str) -> str | None:
    """The page as a crawler without JavaScript gets it; None when that can't be compared."""
    if not renderer_configured():  # local dev: the page itself was read without JavaScript
        return None
    try:
        return fetch_html(url)
    except PreviewError:
        return None  # refused or unreachable for a plain visit: unknown, not hidden


def read(url: str, *, brand: str = "", prompt_words: Iterable[str] = ()) -> PageFacts:
    try:
        html = read_page(url)
        return facts(url, html, brand=brand, prompt_words=prompt_words, raw_html=_before_javascript(url))
    except PreviewError as exc:
        return PageFacts(url=url, error=str(exc))
    except Exception:  # one odd page must not lose the other nine
        logger.exception("geo pillars: page could not be measured: %s", url)
        return PageFacts(url=url, error="Couldn't read the page.")


def clean(url: str) -> str:
    parts = urlparse(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def words_in(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 3 and w not in STOPWORDS}


def about_prompts(urls: Iterable[str], words: Iterable[str]) -> list[str]:
    """The addresses that share at least two words with the tracked prompts, closest first."""
    wanted = set(words)
    scored = [(len(words_in(urlparse(u).path) & wanted), u) for u in urls]
    return [u for n, u in sorted(scored, key=lambda x: -x[0]) if n >= 2]


def _main(url: str) -> bool:
    parts = urlparse(url)
    path = parts.path.rstrip("/")
    if not path or parts.query or parts.scheme not in ("http", "https"):
        return False
    return not (UTILITY.search(path) or FILES.search(path))


def pick(
    home: PageFacts, *, others: Iterable[str] = (), prompt_words: Iterable[str] = (), limit: int = MAX_PAGES
) -> list[str]:
    """The main pages the homepage links to, who-we-are and what-we-sell pages first, with
    up to PROMPT_PAGES places for pages about the tracked prompts (sitemap included)."""
    linked = [u for u in dict.fromkeys(clean(x) for x in home.links if _main(x))]
    known = [*linked, *(clean(u) for u in others if _main(u) and host(u) == host(home.url))]
    relevant = about_prompts(dict.fromkeys(known), prompt_words)[:PROMPT_PAGES]
    near = [u for u in linked if urlparse(u).path.count("/") <= MAX_DEPTH]
    order = {u: i for i, u in enumerate(near)}
    ranked = sorted(
        near, key=lambda u: (not KEY_PAGES.search(urlparse(u).path), urlparse(u).path.count("/"), order[u])
    )
    picked: list[str] = []
    sections: dict[str, int] = {}
    for url in ranked:
        section, _, rest = urlparse(url).path.strip("/").partition("/")
        if rest and section != "pages":
            sections[section] = sections.get(section, 0) + 1
            if sections[section] > MAX_PER_SECTION:
                continue
        if url not in relevant:
            picked.append(url)
    return [*picked[: limit - 1 - len(relevant)], *relevant]


def read_site(
    url: str, *, brand: str = "", prompts: Iterable[str] = (), listed: Iterable[str] = ()
) -> list[PageFacts]:
    """The homepage and its main pages. Only the homepage comes back when it can't be read."""
    asked = sorted(words_in(" ".join(prompts)) - words_in(brand))
    home = read(url, brand=brand, prompt_words=asked)
    if not home.ok:
        return [home]
    chosen = pick(home, others=listed, prompt_words=asked)
    return [home, *(read(u, brand=brand, prompt_words=asked) for u in chosen)]
