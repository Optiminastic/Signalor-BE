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
FORUMS = {
    "reddit.com",
    "quora.com",
    "stackoverflow.com",
    "stackexchange.com",
    "superuser.com",
    "serverfault.com",
    "askubuntu.com",
    "news.ycombinator.com",
    "discord.com",
    "discourse.org",
}
MARKETPLACES = {
    "amazon.com",
    "amazon.in",
    "amazon.co.uk",
    "flipkart.com",
    "ebay.com",
    "etsy.com",
    "walmart.com",
    "alibaba.com",
    "aliexpress.com",
    "indiamart.com",
    "g2.com",
    "capterra.com",
    "getapp.com",
    "softwareadvice.com",
    "trustradius.com",
    "trustpilot.com",
    "yelp.com",
    "tripadvisor.com",
    "producthunt.com",
}
DOCS = {
    "github.com",
    "gitlab.com",
    "bitbucket.org",
    "readthedocs.io",
    "npmjs.com",
    "pypi.org",
    "developer.mozilla.org",
    "docs.python.org",
    # Search engines and maps: tools that point elsewhere, never a rival or vendor.
    "google.com",
    "google.co.in",
    "google.co.uk",
    "bing.com",
    "duckduckgo.com",
    "yahoo.com",
}
SOCIAL = {
    "x.com",
    "twitter.com",
    "youtube.com",
    "linkedin.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "pinterest.com",
    "threads.net",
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
        (FORUMS, C.FORUMS),
        (SOCIAL, C.SOCIAL),
        (NEWS, C.NEWS),
        (BLOGS, C.BLOGS),
        (EDUCATION, C.EDUCATION),
        (MARKETPLACES, C.MARKETPLACES),
        (DOCS, C.DOCS),
    ):
        if _matches(domain, known):
            return category
    if domain.endswith(EDUCATION_SUFFIXES):
        return C.EDUCATION
    return None


def _citations(run, *, naming_only: bool):
    """The run's citations from live prompts' AI answers (Google search rows are not answers)."""
    from .prompt_kpis import NON_AI_ENGINES

    rows = PromptCitation.objects.filter(
        prompt_result__prompt_track__analysis_run=run,
        prompt_result__prompt_track__deleted_at__isnull=True,
    ).exclude(prompt_result__engine__in=NON_AI_ENGINES)
    if naming_only:
        rows = rows.filter(prompt_result__brand_mentioned=True)
    return rows.values_list("url", "domain", "is_brand", "prompt_result__brand_mentioned")


def cited_domains(run, *, naming_only: bool = True) -> tuple[Counter, set[str], Counter]:
    """Citations per domain (in answers that name the brand, or in all answers), the domains
    marked as the brand's, and per domain the citations in answers that name the brand."""
    counts: Counter = Counter()
    naming: Counter = Counter()
    brand: set[str] = set()
    for url, domain, is_brand, named in _citations(run, naming_only=naming_only):
        d = normalize(domain or url)
        if not d:
            continue
        counts[d] += 1
        naming[d] += 1 if named else 0
        if is_brand:
            brand.add(d)
    return counts, brand, naming


def rival_domains(run) -> frozenset[str]:
    """The brand's tracked competitors' sites (the brand's own site excluded)."""
    from .own_brand import is_own_site

    sites = {normalize(c.url or "") for c in run.competitors.all()}
    return frozenset(s for s in sites if s and not is_own_site(s, run.url or ""))


def _known_categories(domains: list[str]) -> dict[str, str]:
    return dict(DomainCategory.objects.filter(domain__in=domains).values_list("domain", "category"))


def _save(labels: dict[str, str], source: str) -> None:
    DomainCategory.objects.bulk_create(
        [DomainCategory(domain=d, category=c, source=source) for d, c in labels.items()],
        ignore_conflicts=True,
    )


def categorise(
    domains: list[str], brand_domains: set[str], rival_domains: frozenset[str] = frozenset()
) -> tuple[dict[str, str | None], list[str]]:
    """Category per domain (None while unknown) and the domains still needing the model.
    Brand domains are always "brand" and the brand's tracked competitors "vendors", for this
    brand only: neither is stored globally as such."""
    known = _known_categories(domains)
    out: dict[str, str | None] = {}
    by_rules: dict[str, str] = {}
    pending: list[str] = []
    for d in domains:
        if any(d == b or d.endswith(f".{b}") for b in brand_domains):
            out[d] = C.BRAND
        elif _matches(d, set(rival_domains)):
            out[d] = C.VENDORS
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
        "- social: social networks and video platforms\n"
        "- forums: forums, Q&A sites, discussion boards and community threads\n"
        "- encyclopedia: reference works and wikis\n"
        "- education: universities, courses, tutorials and learning sites\n"
        "- marketplaces: online marketplaces and shops, review and comparison sites\n"
        "- docs: documentation, developer docs, code hosting, search engines and software utilities\n"
        "- vendors: company, product and service sites (any business selling something)\n"
        "Every domain gets exactly one of these; a business's own site is vendors.\n"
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


def _categorised(run, counts: Counter, brand: set[str], background: bool) -> tuple[list[str], dict, list]:
    """The cited domains (most cited first), their categories, and those still classifying
    (which start classifying in the background)."""
    brand_domain = normalize(run.url or "")
    brands = brand | ({brand_domain} if brand_domain else set())
    domains = [d for d, _n in counts.most_common()]
    categories, pending = categorise(domains, brands, rival_domains(run))
    lock_key = f"domains:classify:{run.pk}"
    if pending and background and cache.add(lock_key, 1, CLASSIFY_LOCK_SECONDS):
        _classify_in_background(pending, lock_key)
    return domains, categories, pending


def domain_analysis(run, *, background: bool = True) -> dict:
    """Domains cited in answers that name the brand, with counts and categories."""
    counts, brand, _ = cited_domains(run)
    domains, categories, pending = _categorised(run, counts, brand, background)
    return {
        "domains": [{"domain": d, "citations": counts[d], "category": categories[d]} for d in domains],
        "pending": len(pending),
    }


def market_citations(run, *, background: bool = True) -> dict:
    """Every domain cited in the AI answers to the brand's prompts (Market Intel), with its
    citations, those in answers that name the brand, and its category."""
    counts, brand, naming = cited_domains(run, naming_only=False)
    domains, categories, pending = _categorised(run, counts, brand, background)
    return {
        "domains": [
            {"domain": d, "citations": counts[d], "naming": naming[d], "category": categories[d]}
            for d in domains
        ],
        "total": sum(counts.values()),
        "pending": len(pending),
    }
