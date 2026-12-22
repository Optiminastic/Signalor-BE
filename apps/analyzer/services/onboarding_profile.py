"""Draft a brand's profile during onboarding, from its own pages and Google only.

Right after the owner enters the brand's name and website, this reads the home page,
up to ``MAX_EXTRA_PAGES`` key pages it links to (About, Services, Industries, Pricing)
and the brand's Google results, then asks one strong model for a profile that uses
those sources only. Fields the sources don't support stay empty: an empty field is
honest, a guessed one is not.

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
from urllib.parse import urlparse

from pydantic import BaseModel, Field

logger = logging.getLogger("apps")

MAX_EXTRA_PAGES = 4
HOME_CHARS = 5000
PAGE_CHARS = 2500
SEARCH_RESULTS = 8
MAX_COMPETITORS = 5
MAX_PRODUCTS = 12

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
    products: list[str] = Field(default_factory=list)
    competitors: list[_Competitor] = Field(default_factory=list)


# ── Sources ───────────────────────────────────────────────────────────────


def key_pages(links: list[str], home: str) -> list[str]:
    """Up to MAX_EXTRA_PAGES same-site links that describe the company, best first."""
    home_host = _host(home)
    ranked: list[tuple[int, str]] = []
    seen: set[str] = set()
    for link in links:
        path = urlparse(link).path.lower().rstrip("/")
        if _host(link) != home_host or not path or path in seen:
            continue
        rank = next((i for i, w in enumerate(KEY_PAGE_WORDS) if w in path), None)
        if rank is None or path.count("/") > 2:
            continue  # deep pages (single posts, products) say little about the company
        seen.add(path)
        ranked.append((rank, link))
    return [link for _, link in sorted(ranked)[:MAX_EXTRA_PAGES]]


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


def _meta_description(result) -> str:
    tag = result.soup.find("meta", attrs={"name": "description"}) if result.soup else None
    return (tag.get("content") or "").strip() if tag else ""


def read_site(url: str) -> list[dict]:
    """The home page and its key pages as [{url, text}]; empty when the site can't be read."""
    home = _page(url)
    if home is None:
        return []
    meta = _meta_description(home)
    pages = [{"url": url, "text": f"{meta}\n{home.text}".strip()[:HOME_CHARS]}]
    extra = key_pages(home.internal_links or [], url)
    with ThreadPoolExecutor(max_workers=MAX_EXTRA_PAGES) as pool:
        for link, result in zip(extra, pool.map(_page, extra), strict=True):
            if result is not None and result.text:
                pages.append({"url": link, "text": result.text[:PAGE_CHARS]})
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


def _brief(brand: str, url: str, sources: list[dict]) -> str:
    listed = "\n\n".join(f"[S{i + 1}] {s['url']}\n{s['text']}" for i, s in enumerate(sources))
    return (
        f"Write a factual profile of the brand {brand} ({url}) for its owner to check.\n"
        "Use ONLY the sources below. If the sources do not say something, leave that field "
        'empty ("" or []). Never fill a field from general knowledge or by guessing.\n'
        "- identity.short_description: 2-3 plain sentences on what the company does and for whom.\n"
        '- identity.industry and positioning.category: short labels, e.g. "IT services and consulting".\n'
        "- products: the products or services it sells, as short names.\n"
        "- audience.primary_segment: who buys it. audience.target_markets: countries or regions served.\n"
        "- positioning.differentiators: what the sources say sets it apart, max 4.\n"
        f"- competitors: companies the sources name as rivals or alternatives, max {MAX_COMPETITORS}, "
        "with their website when given. Not partners, clients or tools it uses.\n\n"
        f"SOURCES:\n{listed}"
    )


def _ask(brand: str, url: str, sources: list[dict]) -> DraftProfile | None:
    from core.llm.structured import ask_structured

    return ask_structured(
        _brief(brand, url, sources),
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


def _sections(draft: DraftProfile, brand: str, url: str, sources: list[dict]) -> dict:
    identity = draft.identity.model_dump()
    identity["name"] = identity.get("name") or brand  # what the owner typed wins when empty
    identity["url"] = url  # deterministic, never the model's
    products = [p.strip() for p in draft.products if p.strip()][:MAX_PRODUCTS]
    return {
        "identity": identity,
        "positioning": draft.positioning.model_dump(),
        "audience": draft.audience.model_dump(),
        "canonical_facts": {"products": products},
        "competitors": grounded_competitors(draft, sources, url),
        "sources": {"onboarding": [s["url"] for s in sources if s["url"]]},
    }


def _confidence(pages: list[dict], search: list[dict]) -> float:
    return round(min(1.0, 0.2 * len(pages) + (0.2 if search else 0.0)), 2)


def _has_draft(profile) -> bool:
    """An onboarding draft is already saved (it records which sources it read)."""
    return "onboarding" in (profile.sources or {}) and profile.status == profile.Status.PENDING


def draft_profile(organization, *, brand: str, url: str):
    """Draft and save the brand's PENDING profile; returns the BrandProfile.

    An APPROVED profile, or an onboarding draft already saved, is returned unchanged. When
    neither the site nor search could be read, or the model failed, an empty PENDING
    profile (name and website only, confidence 0) is saved so the owner can fill it
    in by hand and approve it.
    """
    from apps.organizations.models import BrandProfile

    existing = BrandProfile.objects.filter(organization=organization).first()
    if existing and (existing.status == BrandProfile.Status.APPROVED or _has_draft(existing)):
        return existing  # never clobber approval; reopening the step reuses its draft
    pages = read_site(url)
    search = search_results(brand, url)
    sources = pages + search
    draft = _ask(brand, url, sources) if sources else None
    if draft is None:
        sections, confidence = _sections(DraftProfile(), brand, url, []), 0.0
    else:
        sections, confidence = _sections(draft, brand, url, sources), _confidence(pages, search)
    sections = _with_suggestions(sections, brand, url)
    profile, _ = BrandProfile.objects.update_or_create(
        organization=organization,
        defaults={"status": BrandProfile.Status.PENDING, "confidence": confidence, **sections},
    )
    return profile
