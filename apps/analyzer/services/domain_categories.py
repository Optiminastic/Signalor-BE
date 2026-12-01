"""Domain analysis: which kinds of sites AI answers cite when they name the brand.

Counts come from the run's PromptCitation rows (answers that name the brand).
Categories: rules first (well-known sites), then one batched model call for the
rest, cached globally per domain in DomainCategory. A domain the model can't
label stays unknown (null) and is retried later; it is never guessed."""

from __future__ import annotations

import logging
import threading
from collections import Counter
from urllib.parse import urlparse

from django.core.cache import cache
from django.db import close_old_connections

from apps.analyzer.models import DomainCategory, PromptCitation

logger = logging.getLogger(__name__)

C = DomainCategory.Category
CATEGORIES = {c.value for c in C}
MODEL_BATCH = 40
CLASSIFY_LOCK_SECONDS = 600

ENCYCLOPEDIA = {
    "wikipedia.org",
    "britannica.com",
    "wikidata.org",
    "wikimedia.org",
    "fandom.com",
    "investopedia.com",
}
SOCIAL = {
    "reddit.com",
    "x.com",
    "twitter.com",
    "youtube.com",
    "linkedin.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "quora.com",
    "pinterest.com",
    "threads.net",
    "news.ycombinator.com",
    "discord.com",
    "stackoverflow.com",
    "stackexchange.com",
}
NEWS = {
    "nytimes.com",
    "theguardian.com",
    "bbc.co.uk",
    "bbc.com",
    "reuters.com",
    "bloomberg.com",
    "forbes.com",
    "cnbc.com",
    "techcrunch.com",
    "theverge.com",
    "wired.com",
    "businessinsider.com",
    "wsj.com",
    "ft.com",
    "cnn.com",
    "economictimes.indiatimes.com",
    "timesofindia.indiatimes.com",
    "thehindu.com",
    "ndtv.com",
    "venturebeat.com",
}
BLOGS = {
    "medium.com",
    "substack.com",
    "dev.to",
    "blogspot.com",
    "wordpress.com",
    "hashnode.dev",
    "tumblr.com",
    "ghost.io",
}
EDUCATION = {
    "coursera.org",
    "edx.org",
    "khanacademy.org",
    "udemy.com",
    "mit.edu",
    "w3schools.com",
    "geeksforgeeks.org",
}
EDUCATION_SUFFIXES = (".edu", ".ac.uk", ".ac.in", ".edu.au", ".edu.in")


def normalize(value: str) -> str:
    host = urlparse(value if "//" in value else f"//{value}").hostname or ""
    return host.lower().removeprefix("www.")


def _matches(domain: str, known: set[str]) -> bool:
    return any(domain == k or domain.endswith(f".{k}") for k in known)


def rule_category(domain: str, brand_domain: str = "") -> str | None:
    """The category from rules alone, or None when a model has to decide."""
    if brand_domain and (domain == brand_domain or domain.endswith(f".{brand_domain}")):
        return C.BRAND
    for known, category in (
        (ENCYCLOPEDIA, C.ENCYCLOPEDIA),
        (SOCIAL, C.SOCIAL),
        (NEWS, C.NEWS),
        (BLOGS, C.BLOGS),
        (EDUCATION, C.EDUCATION),
    ):
        if _matches(domain, known):
            return category
    if domain.endswith(EDUCATION_SUFFIXES):
        return C.EDUCATION
    return None


def cited_domains(run) -> tuple[Counter, set[str]]:
    """Citations per domain in answers that name the brand, and domains marked as the brand's."""
    rows = PromptCitation.objects.filter(
        prompt_result__prompt_track__analysis_run=run,
        prompt_result__prompt_track__deleted_at__isnull=True,
        prompt_result__brand_mentioned=True,
    ).values_list("url", "domain", "is_brand")
    counts: Counter = Counter()
    brand: set[str] = set()
    for url, domain, is_brand in rows:
        d = normalize(domain or url)
        if not d:
            continue
        counts[d] += 1
        if is_brand:
            brand.add(d)
    return counts, brand


def _known_categories(domains: list[str]) -> dict[str, str]:
    return dict(DomainCategory.objects.filter(domain__in=domains).values_list("domain", "category"))


def _save(labels: dict[str, str], source: str) -> None:
    DomainCategory.objects.bulk_create(
        [DomainCategory(domain=d, category=c, source=source) for d, c in labels.items()],
        ignore_conflicts=True,
    )


def categorise(domains: list[str], brand_domains: set[str]) -> tuple[dict[str, str | None], list[str]]:
    """Category per domain (None while unknown) and the domains still needing the model.
    Brand domains are always "brand" for this brand, and never stored globally as such."""
    known = _known_categories(domains)
    out: dict[str, str | None] = {}
    by_rules: dict[str, str] = {}
    pending: list[str] = []
    for d in domains:
        if any(d == b or d.endswith(f".{b}") for b in brand_domains):
            out[d] = C.BRAND
        elif d in known:
            out[d] = known[d]
        elif (rule := rule_category(d)) is not None:
            out[d] = by_rules[d] = rule
        else:
            out[d] = None
            pending.append(d)
    if by_rules:
        _save(by_rules, DomainCategory.Source.RULES)
    return out, pending


def _model_prompt(domains: list[str]) -> str:
    allowed = ", ".join(sorted(CATEGORIES - {C.BRAND}))
    listing = "\n".join(domains)
    return (
        "Classify each website domain into exactly one category by what kind of site it is.\n"
        f"Allowed categories: {allowed}.\n"
        "- news: news outlets and media publications\n- blogs: blogs, personal sites, company blogs, newsletters\n"
        "- social: social networks, forums, Q&A and community sites\n- encyclopedia: reference works and wikis\n"
        "- education: universities, courses, tutorials and learning sites\n"
        "- unclassified: anything else (vendors, product sites, documentation, marketplaces, tools)\n"
        "Return ONLY a JSON object mapping each domain to its category.\n\n"
        f"Domains:\n{listing}"
    )


def classify_with_model(domains: list[str]) -> dict[str, str]:
    """One batched model call; only answers in the allowed set are kept."""
    from apps.analyzer.pipeline.model_routing import model_for
    from core.llm.client import ask_llm
    from core.llm.structured import extract_json

    batch = domains[:MODEL_BATCH]
    if not batch:
        return {}
    text = ask_llm(
        _model_prompt(batch),
        preferred_provider=model_for("domain_classification"),
        max_tokens=1500,
        purpose="Domain Classification",
    )
    data = extract_json(text or "", expect=dict) or {}
    labels = {normalize(str(k)): str(v).strip().lower() for k, v in data.items()}
    return {d: labels[d] for d in batch if labels.get(d) in CATEGORIES - {C.BRAND}}


def _classify_in_background(domains: list[str], lock_key: str) -> None:
    def work() -> None:
        close_old_connections()
        try:
            labels = classify_with_model(domains)
            if labels:
                _save(labels, DomainCategory.Source.MODEL)
        except Exception:  # noqa: BLE001 - unknown stays null and is retried; never guessed
            logger.exception("domain classification failed for %d domains", len(domains))
        finally:
            cache.delete(lock_key)
            close_old_connections()

    threading.Thread(target=work, daemon=True).start()


def domain_analysis(run, *, background: bool = True) -> dict:
    """Cited domains with counts and categories; unknown ones start classifying."""
    counts, brand = cited_domains(run)
    brand_domain = normalize(run.url or "")
    brands = brand | ({brand_domain} if brand_domain else set())
    domains = [d for d, _n in counts.most_common()]
    categories, pending = categorise(domains, brands)
    lock_key = f"domains:classify:{run.pk}"
    if pending and background and cache.add(lock_key, 1, CLASSIFY_LOCK_SECONDS):
        _classify_in_background(pending, lock_key)
    return {
        "domains": [{"domain": d, "citations": counts[d], "category": categories[d]} for d in domains],
        "pending": len(pending),
    }
