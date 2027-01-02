"""Draft a brand's profile during onboarding, from its own pages and Google only.

Right after the owner enters the brand's name and website, this reads the home page,
up to ``MAX_EXTRA_PAGES`` key pages it links to (About, Services, Industries, Pricing)
and the brand's Google results, then asks one strong model for a profile that uses
those sources only. Fields the sources don't support stay empty: an empty field is
honest, a guessed one is not.

A saved draft is reused, but its empty fields are tried again (at most once a day), and
only those are filled: what is already there is never changed.

The draft is saved as the brand's PENDING BrandProfile; the owner edits and approves
it in the wizard, and only then does it become the verified brand card that prompts
and every later analysis read (organizations/services/brand_context.py). An APPROVED
profile is never overwritten here.

Competitors come from two places: rivals the fetched sources name (kept only if the
name really appears there), then direct competitors a model suggests for the brand's
market (``suggest_competitors``). The owner confirms or edits the list in the wizard,
and the analysis then measures only those brands.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import urlparse

from bs4 import NavigableString
from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, Field, field_validator

from apps.accounts.product_allowance import product_allowance

from . import product_links

logger = logging.getLogger("apps")

MAX_EXTRA_PAGES = 4
HOME_CHARS = 5000
PAGE_CHARS = 2500
SEARCH_RESULTS = 8
MAX_COMPETITORS = 5
RETRY_AFTER = timedelta(days=1)

# Links worth reading to learn what a company does, most telling first.
KEY_PAGE_WORDS = (
    "about",
    "company",
    "who-we-are",
    "what-we-do",
    "services",
    "solutions",
    "products",
    "industries",
    "pricing",
    "platform",
)
# One more page is kept for where the company works, which tells its main market.
LOCATION_WORDS = ("footprint", "locations", "offices", "where-we-are", "contact")


class _Identity(BaseModel):
    name: str = ""
    short_description: str = ""
    industry: str = ""
    hq_location: str = ""


class _Positioning(BaseModel):
    category: str = ""
    value_proposition: str = ""
    differentiators: list[str] = Field(default_factory=list)


class _Audience(BaseModel):
    primary_segment: str = ""
    target_markets: list[str] = Field(default_factory=list)
    use_cases: list[str] = Field(default_factory=list)


class _Competitor(BaseModel):
    name: str
    url: str = ""


class _Suggested(BaseModel):
    competitors: list[_Competitor] = Field(default_factory=list)


class DraftProfile(BaseModel):
    identity: _Identity = Field(default_factory=_Identity)
    positioning: _Positioning = Field(default_factory=_Positioning)
    audience: _Audience = Field(default_factory=_Audience)
    products: list[product_links.DraftProduct] = Field(default_factory=list)
    competitors: list[_Competitor] = Field(default_factory=list)

    @field_validator("products", mode="before")
    @classmethod
    def _names_only(cls, value):
        """A model sometimes gives plain names; those are products without a link."""
        return [{"name": p} if isinstance(p, str) else p for p in value or []]


# ── Sources ───────────────────────────────────────────────────────────────


def key_pages(links: list[str], home: str) -> list[str]:
    """Same-site links worth reading: up to MAX_EXTRA_PAGES that describe the company, of
    different kinds first (About, then Services, ...), and one that says where it works."""
    home_host = _host(home)
    ranked: list[tuple[int, int, str]] = []  # (how many of this kind came before, kind, link)
    places: list[tuple[int, str]] = []
    seen: set[str] = set()
    kinds: dict[int, int] = {}
    for link in links:
        path = urlparse(link).path.lower().rstrip("/")
        if _host(link) != home_host or not path or path in seen:
            continue
        if path.count("/") > 2:
            continue  # deep pages (single posts, products) say little about the company
        place = next((i for i, w in enumerate(LOCATION_WORDS) if w in path), None)
        rank = next((i for i, w in enumerate(KEY_PAGE_WORDS) if w in path), None)
        if place is not None:
            places.append((place, link))
        elif rank is not None:
            ranked.append((kinds.get(rank, 0), rank, link))
            kinds[rank] = kinds.get(rank, 0) + 1
        seen.add(path)
    best = sorted(ranked, key=lambda r: r[:2])[:MAX_EXTRA_PAGES]
    return [link for *_, link in best] + [link for _, link in sorted(places)[:1]]


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _page(url: str):
    from ..pipeline.crawler import crawl_page

    try:
        result = crawl_page(url)
    except Exception:  # noqa: BLE001 - a page we cannot read is just left out
        logger.info("onboarding profile: could not read %s", url, exc_info=True)
        return None
    return result if result.ok else None


def _browser_page(url: str):
    """The page read by our headless browser, for sites that refuse a plain visit."""
    from ..pipeline.crawler import CrawlResult, _populate_from_html
    from ..site_audit.client import renderer_configured
    from .page_preview import PreviewError, read_page

    if not renderer_configured():
        return None
    result = CrawlResult(url=url)
    try:
        return result if _populate_from_html(result, read_page(url), url) else None
    except PreviewError:
        logger.info("onboarding profile: the browser could not read %s either", url)
        return None


def _extra_page(url: str):
    """Office lists are often drawn on a map by scripts, so those pages need the browser."""
    is_place = any(w in urlparse(url).path.lower() for w in LOCATION_WORDS)
    return (_browser_page(url) if is_place else None) or _page(url)


def _meta_description(result) -> str:
    tag = result.soup.find("meta", attrs={"name": "description"}) if result.soup else None
    return (tag.get("content") or "").strip() if tag else ""


def _strings(result) -> list[str]:
    """The visible pieces of text; comments, scripts and styles are other string types."""
    found = result.soup.find_all(string=True)
    return [s.strip() for s in found if type(s) is NavigableString and s.strip()]


def _own_text(result, home) -> str:
    """The page without what the home page also shows: a big menu would otherwise fill the
    whole excerpt of every page and hide what the page says."""
    if not (result.soup and home.soup):
        return result.text
    shared = set(_strings(home))
    return " ".join(s for s in _strings(result) if s not in shared) or result.text


def read_site(url: str) -> list[dict]:
    """The home page and its key pages as [{url, text}]; empty when the site can't be read.
    The home page also carries ``links``: the pages on it that could be products or services."""
    home, read = _page(url), _extra_page
    if home is None:
        home, read = _browser_page(url), _browser_page
    if home is None:
        return []
    meta = _meta_description(home)
    pages = [{"url": url, "text": f"{meta}\n{home.text}".strip()[:HOME_CHARS]}]
    pages[0]["links"] = product_links.collect(home.soup, url)
    extra = key_pages(home.internal_links or [], url)
    with ThreadPoolExecutor(max_workers=MAX_EXTRA_PAGES + 1) as pool:
        for link, result in zip(extra, pool.map(read, extra), strict=True):
            if result is not None and result.text:
                pages.append({"url": link, "text": _own_text(result, home)[:PAGE_CHARS]})
    return pages


def search_results(brand: str, url: str) -> list[dict]:
    """The brand's Google results as [{url, text}]; empty when search is unavailable."""
    from core.llm import serper

    data = serper.search(f"{brand} {_host(url)}".strip(), num=SEARCH_RESULTS)
    if not data:
        return []
    return [
        {"url": item.get("link") or "", "text": f"{item.get('title', '')}. {item.get('snippet', '')}"}
        for item in (data.get("organic") or [])[:SEARCH_RESULTS]
    ]


# ── Model ─────────────────────────────────────────────────────────────────


def _brief(brand: str, url: str, sources: list[dict], links: list[dict], products: int) -> str:
    wanted = products + product_links.SPARE_PRODUCTS
    listed = "\n\n".join(f"[S{i + 1}] {s['url']}\n{s['text']}" for i, s in enumerate(sources))
    return (
        f"Write a factual profile of the brand {brand} ({url}) for its owner to check.\n"
        "Use ONLY the sources below. If the sources do not say something, leave that field "
        'empty ("" or []). Never fill a field from general knowledge or by guessing.\n'
        "- identity.short_description: 2-3 plain sentences on what the company does and for whom.\n"
        '- identity.industry and positioning.category: short labels, e.g. "IT services and consulting".\n'
        f"- products: its main products or services, each with a short name: {wanted} when it has that "
        "many, never more, the most important first. Start with its core business: what most customers "
        f"come to it for. The first {products} together must cover the different things it sells, so no "
        "near-duplicates there: one style, model or version of a range is part of that range, so give the "
        "range. Between equals, prefer what it puts forward itself (the notes in LINKS: main menu, linked "
        "often, in Google results); those notes are a hint, not a ranking. Only things it sells: no offers, "
        "sales, gift cards, tools, calculators, learning or help pages. Prefer ranges or categories over "
        "single items, unless it only sells a few. "
        "link = the number of the page in LINKS that is about that product, 0 when none is. "
        "Never use a page that lists everything it sells.\n"
        "- audience.primary_segment: who buys it.\n"
        "- audience.target_markets: countries or regions served, the main one first: where the sources "
        "show most of its customers or offices, else its headquarters country.\n"
        "- positioning.differentiators: what the sources say sets it apart, max 4.\n"
        f"- competitors: companies the sources name as rivals or alternatives, max {MAX_COMPETITORS}, "
        "with their website when given. Not partners, clients or tools it uses.\n\n"
        f"LINKS:\n{product_links.listed(links) or 'none'}\n\nSOURCES:\n{listed}"
    )


def _ask(
    brand: str, url: str, sources: list[dict], links: list[dict], products: int = product_links.MAX_PRODUCTS
) -> DraftProfile | None:
    from core.llm.structured import ask_structured

    return ask_structured(
        _brief(brand, url, sources, links, products),
        DraftProfile,
        tier="strong",
        max_tokens=1500,
        temperature=0.0,
        purpose="Onboarding brand profile",
    )


def _suggest_brief(brand: str, url: str, about: str, market: str) -> str:
    where = market or "the market its website serves"
    return (
        f"Name up to {MAX_COMPETITORS} real, direct competitors of {brand} ({url}) in {where}.\n"
        f"What {brand} does: {about or 'see its website'}\n"
        "Direct = sells the same kind of product or service to the same buyers in that market. "
        "Not partners, clients, marketplaces, media or tools it uses. Give each one's main website "
        "domain. Only companies you are confident exist; return fewer rather than guess."
    )


def suggest_competitors(brand: str, url: str, *, about: str = "", market: str = "") -> list[dict]:
    """Direct competitors a model knows for the brand in ``market`` ({name, url}); [] on failure."""
    from core.llm.structured import ask_structured

    out = ask_structured(
        _suggest_brief(brand, url, about[:600], market[:60]),
        _Suggested,
        tier="strong",
        max_tokens=600,
        temperature=0.0,
        purpose="Onboarding competitor suggestions",
    )
    return _clean_competitors(out.competitors if out else [], url)


def _clean_competitors(rows: list[_Competitor], own_url: str) -> list[dict]:
    own = _host(own_url)
    out, seen = [], set()
    for c in rows:
        name, site = c.name.strip(), c.url.strip()
        if site and "://" not in site:
            site = f"https://{site}"
        if not name or name.lower() in seen or (site and _host(site) == own):
            continue
        seen.add(name.lower())
        out.append({"name": name[:255], "url": site[:2048]})
    return out[:MAX_COMPETITORS]


def _with_suggestions(sections: dict, brand: str, url: str) -> dict:
    """The grounded competitors, topped up with suggested ones for the brand's first market."""
    have = sections["competitors"]
    if len(have) >= MAX_COMPETITORS:
        return sections
    markets = sections["audience"].get("target_markets") or []
    about = sections["identity"].get("short_description") or ""
    extra = suggest_competitors(brand, url, about=about, market=markets[0] if markets else "")
    names = {c["name"].lower() for c in have}
    sections["competitors"] = (have + [c for c in extra if c["name"].lower() not in names])[:MAX_COMPETITORS]
    return sections


# ── Checks and saving ─────────────────────────────────────────────────────


def grounded_competitors(draft: DraftProfile, sources: list[dict], own_url: str) -> list[dict]:
    """Competitors whose name appears in the sources and that aren't the brand itself."""
    corpus = " ".join(s["text"] for s in sources).lower()
    own = _host(own_url)
    out, seen = [], set()
    for c in draft.competitors:
        name = c.name.strip()
        key = name.lower()
        if not name or key in seen or not re.search(rf"\b{re.escape(key)}\b", corpus):
            continue
        site = c.url.strip()
        if site and "://" not in site:
            site = f"https://{site}"
        if site and _host(site) == own:
            continue
        seen.add(key)
        out.append({"name": name[:255], "url": site[:2048]})
    return out[:MAX_COMPETITORS]


def _sections(
    draft: DraftProfile,
    brand: str,
    url: str,
    sources: list[dict],
    links: list[dict] | None = None,
    products: int = product_links.MAX_PRODUCTS,
) -> dict:
    identity = draft.identity.model_dump()
    identity["name"] = identity.get("name") or brand  # what the owner typed wins when empty
    identity["url"] = url  # deterministic, never the model's
    return {
        "identity": identity,
        "positioning": draft.positioning.model_dump(),
        "audience": draft.audience.model_dump(),
        "canonical_facts": product_links.resolve(draft.products, links or [], products),
        "competitors": grounded_competitors(draft, sources, url),
        "sources": {"onboarding": [s["url"] for s in sources if s["url"]]},
    }


def _confidence(pages: list[dict], search: list[dict]) -> float:
    return round(min(1.0, 0.2 * len(pages) + (0.2 if search else 0.0)), 2)


def _has_draft(profile) -> bool:
    """An onboarding draft is already saved (it records which sources it read)."""
    return "onboarding" in (profile.sources or {}) and profile.status == profile.Status.PENDING


def _read_sources(organization, brand: str, url: str) -> tuple[dict, float]:
    """(profile sections, confidence) from a fresh reading of the site and Google."""
    products = product_allowance(organization.owner_email)["found"]
    pages, search = read_site(url), search_results(brand, url)
    sources = pages + search
    links = product_links.mark_found(pages[0].get("links", []) if pages else [], search)
    draft = _ask(brand, url, sources, links, products) if sources else None
    if draft is None:
        sections, confidence = _sections(DraftProfile(), brand, url, []), 0.0
    else:
        sections = _sections(draft, brand, url, sources, links, products)
        confidence = _confidence(pages, search)
        sections["sources"] |= {"website_pages": len(pages), "search_results": len(search)}
    sections["sources"]["checked_at"] = timezone.now().isoformat()
    return sections, confidence


def _empty(value: object) -> bool:
    return not (value.strip() if isinstance(value, str) else value)


# The form's fields that live in a section, as (section, key). Competitors are a list of their own.
FORM_FIELDS = (
    ("identity", "short_description"),
    ("positioning", "category"),
    ("positioning", "differentiators"),
    ("audience", "primary_segment"),
    ("audience", "target_markets"),
    ("canonical_facts", "products"),
)


def _gaps(profile) -> list[tuple[str, str]]:
    gaps = [(s, k) for s, k in FORM_FIELDS if _empty((getattr(profile, s) or {}).get(k))]
    if not _empty((profile.identity or {}).get("industry")):
        gaps = [g for g in gaps if g != ("positioning", "category")]  # the form shows the industry
    return gaps


def _due(profile) -> bool:
    """The saved draft has empty fields and they weren't tried in the last day."""
    if not _gaps(profile) and profile.competitors:
        return False
    try:
        checked = datetime.fromisoformat((profile.sources or {}).get("checked_at") or "")
    except ValueError:
        return True  # saved before the time was kept
    return timezone.now() - checked > RETRY_AFTER


def _fill_gaps(profile, *, brand: str, url: str):
    """Read again and fill only what is empty; anything already there stays as it is."""
    from apps.organizations.models import BrandProfile

    found, confidence = _read_sources(profile.organization, brand, url)
    if not profile.competitors:
        # Suggest for what the owner already has on the form, not only for this reading.
        for section, key in (("identity", "short_description"), ("audience", "target_markets")):
            kept = (getattr(profile, section) or {}).get(key)
            found[section][key] = found[section].get(key) if _empty(kept) else kept
        found = _with_suggestions(found, brand, url)
    with transaction.atomic():
        saved = BrandProfile.objects.select_for_update().get(pk=profile.pk)
        if saved.status != BrandProfile.Status.PENDING:
            return saved  # reviewed while we were reading
        for section, key in _gaps(saved):
            filled = {key: found[section].get(key)}
            if key == "products":
                filled["product_links"] = found[section].get("product_links", {})
            setattr(saved, section, {**(getattr(saved, section) or {}), **filled})
        saved.competitors = saved.competitors or found["competitors"]
        read = bool(found["sources"]["onboarding"])
        fresh = found["sources"] if read else {"checked_at": found["sources"]["checked_at"]}
        saved.sources = {**(saved.sources or {}), **fresh}
        saved.confidence = max(saved.confidence, confidence)
        saved.save()
    return saved


def draft_profile(organization, *, brand: str, url: str):
    """Draft and save the brand's PENDING profile; returns the BrandProfile.

    An APPROVED profile is returned unchanged, and so is a saved onboarding draft, except that
    its empty fields are tried again at most once a day. When neither the site nor search
    could be read, or the model failed, an empty PENDING profile (name and website only,
    confidence 0) is saved so the owner can fill it in by hand and approve it.
    """
    from apps.organizations.models import BrandProfile

    existing = BrandProfile.objects.filter(organization=organization).first()
    if existing and existing.status == BrandProfile.Status.APPROVED:
        return existing  # never clobber approval
    if existing and _has_draft(existing):
        return _fill_gaps(existing, brand=brand, url=url) if _due(existing) else existing
    sections, confidence = _read_sources(organization, brand, url)
    sections = _with_suggestions(sections, brand, url)
    profile, _ = BrandProfile.objects.update_or_create(
        organization=organization,
        defaults={"status": BrandProfile.Status.PENDING, "confidence": confidence, **sections},
    )
    return profile
