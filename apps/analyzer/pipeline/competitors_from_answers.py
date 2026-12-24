"""Competitors named in the brand's own AI answers: a second grounded source.

The search-grounded path (competitors.py) drops every rival that is not in the
live search results, so a thin or failing search leaves a brand with zero
competitors. The AI engines' answers to the brand's tracked prompts already cite
the brand's rivals. Candidates here come ONLY from those cited domains; the
model picks direct competitors from that list and can never add one from memory
(the same grounding rule as the search path)."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass

from django.db.models import Q

from ..models import Competitor, DomainCategory, PromptCitation
from ..services.domain_categories import normalize, rule_category
from .competitors import NON_COMPETITOR_HOST_HINTS

logger = logging.getLogger(__name__)

MAX_COMPETITORS = 5
MIN_CITATIONS = 2  # cited in at least two answers, so one-off links don't qualify
MAX_CANDIDATES = 25
TITLES_PER_DOMAIN = 2
ABOUT_CHARS = 300
NOT_COMPANY = set(DomainCategory.Category.values) - {"brand", "vendors"}
COMMUNITIES = {"social", "forums", "video"}


def _family(category: str | None) -> str | None:
    """Social networks, forums and video platforms are one family: they are each other's rivals."""
    return "social" if category in COMMUNITIES else category


MARKETPLACE_HOSTS = (
    "amazon.",
    "flipkart.",
    "ebay.",
    "etsy.",
    "meesho.",
    "myntra.",
    "aliexpress.",
    "walmart.",
    "indiamart.",
    "justdial.",
    "g2.com",
    "capterra.",
    "trustpilot.",
    "yelp.",
    "getapp.",
    "producthunt.",
    "alternativeto.",
    "google.com",
    "apple.com/app-store",
    "play.google.com",
)


def _excluded(domain: str, brand_domain: str, existing: set[str], known: dict[str, str]) -> bool:
    """Not a rival: the brand itself, already listed, a marketplace, or a kind of site that is
    not a company. The brand's OWN kind is never excluded: a social network's rivals are social
    sites, a news site's rivals are news sites (x.com otherwise got only tools and news)."""
    if not domain or domain == brand_domain or domain.endswith(f".{brand_domain}") or domain in existing:
        return True
    if any(h in domain for h in MARKETPLACE_HOSTS):
        return True
    category = rule_category(domain) or known.get(domain)
    brand_category = rule_category(brand_domain) or known.get(brand_domain)
    if brand_category in NOT_COMPANY and _family(category) == _family(brand_category):
        return False
    if any(h in domain for h in NON_COMPETITOR_HOST_HINTS):
        return True
    return category in NOT_COMPANY


def answer_candidates(run, brand_domain: str, existing: set[str]) -> list[dict]:
    """Domains cited across the run's answers (not the brand's), most cited first."""
    rows = (
        PromptCitation.objects.filter(
            prompt_result__prompt_track__analysis_run=run,
            prompt_result__prompt_track__deleted_at__isnull=True,
        )
        .filter(Q(is_brand=False))
        .values_list("url", "domain", "title")
    )
    counts: Counter = Counter()
    titles: dict[str, list[str]] = defaultdict(list)
    for url, domain, title in rows:
        d = normalize(domain or url)
        counts[d] += 1
        if title and len(titles[d]) < TITLES_PER_DOMAIN and title not in titles[d]:
            titles[d].append(title[:120])
    known = dict(DomainCategory.objects.filter(domain__in=list(counts)).values_list("domain", "category"))
    out = []
    for d, n in counts.most_common():
        if n >= MIN_CITATIONS and not _excluded(d, brand_domain, existing, known):
            out.append({"domain": d, "citations": n, "titles": titles[d]})
        if len(out) >= MAX_CANDIDATES:
            break
    return out


@dataclass(frozen=True)
class Brand:
    name: str
    domain: str
    about: str = ""  # homepage title + meta description: what the brand actually does


def brand_about(home) -> str:
    """What the brand does, from the crawled homepage's title and meta description."""
    soup = getattr(home, "soup", None)
    if soup is None:
        return ""
    title = soup.find("title")
    meta = soup.find("meta", attrs={"name": "description"})
    parts = [title.get_text(strip=True) if title else "", (meta.get("content") or "").strip() if meta else ""]
    return " - ".join(p for p in parts if p)[:ABOUT_CHARS]


def _prompt(brand: Brand, candidates: list[dict], limit: int) -> str:
    listing = "\n".join(
        f"- {c['domain']} (cited {c['citations']}x){': ' + ' | '.join(c['titles']) if c['titles'] else ''}"
        for c in candidates
    )
    about = f"What the brand does: {brand.about}\n" if brand.about else ""
    return (
        f"Brand: {brand.name} ({brand.domain}).\n{about}"
        "These sites were cited by AI engines when answering questions in this brand's market.\n"
        f"Pick up to {limit} DIRECT competitors: companies offering the SAME kind of product or service as the "
        "brand, that a customer could choose INSTEAD of the brand. NOT competitors: tools, apps and services built "
        "on top of the brand's platform, its partners, its customers, publishers, review sites, listicles, "
        "directories and marketplaces.\n"
        "Only choose domains from the list. Never add a company that is not listed. Fewer than "
        f"{limit}, or none, is fine when the list has no real rivals.\n"
        'Return ONLY a JSON array: [{"domain": "...", "name": "Company name"}].\n\n'
        f"Cited sites:\n{listing}"
    )


def select_rivals(brand: Brand, candidates: list[dict], limit: int) -> list[dict]:
    """The model's picks, kept only when the domain is one of the candidates."""
    from core.llm.client import ask_llm
    from core.llm.structured import extract_json

    from .model_routing import model_for

    if not candidates or limit <= 0:
        return []
    text = ask_llm(
        _prompt(brand, candidates, limit),
        preferred_provider=model_for("competitor_from_answers"),
        max_tokens=600,
        purpose="Competitors From AI Answers",
    )
    picked = extract_json(text or "", expect=list) or []
    allowed = {c["domain"]: c for c in candidates}
    out: list[dict] = []
    for item in picked:
        if not isinstance(item, dict):
            continue
        d = normalize(str(item.get("domain") or ""))
        if d in allowed and d not in {o["domain"] for o in out}:
            out.append(
                {"domain": d, "name": str(item.get("name") or d)[:255], "citations": allowed[d]["citations"]}
            )
    return out[:limit]


def add_from_answers(run, brand_name: str, about: str = "") -> int:
    """Top up the run's competitors (to 5) with rivals named in its AI answers.
    ``about`` says what the brand does (see brand_about), so tools built on it aren't picked."""
    existing_rows = list(Competitor.objects.filter(analysis_run=run).values_list("url", flat=True))
    existing = {normalize(u) for u in existing_rows}
    needed = MAX_COMPETITORS - len(existing_rows)
    if needed <= 0:
        return 0
    brand_domain = normalize(run.url or "")
    brand = Brand(brand_name, brand_domain, about)
    rivals = select_rivals(brand, answer_candidates(run, brand_domain, existing), needed)
    for r in rivals:
        Competitor.objects.create(
            analysis_run=run,
            name=r["name"],
            url=f"https://{r['domain']}",
            discovery_source="ai_answers",
        )
    if rivals:
        logger.info("Run %s: added %d competitors named in AI answers", run.pk, len(rivals))
    return len(rivals)
