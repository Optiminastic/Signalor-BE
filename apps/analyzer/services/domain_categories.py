"""Domain analysis: which kinds of sites AI answers cite when they name the brand.

Counts come from the run's PromptCitation rows (answers that name the brand).
Categories: well-known sites first (``domain_types``), then one batched model call for
the rest, cached globally per domain in DomainCategory. A domain the model can't
label stays unknown (null) and is retried later; it is never guessed."""

from __future__ import annotations

import logging
import re
import threading
from collections import Counter
from urllib.parse import urlparse

from django.core.cache import cache
from django.db import close_old_connections

from apps.analyzer.models import DomainCategory, PromptCitation

from .domain_types import known_type

logger = logging.getLogger(__name__)

C = DomainCategory.Category
CATEGORIES = {c.value for c in C}
# Shown for the brand's tracked competitors only; depends on the brand, so never stored.
COMPETITORS = "competitors"
MODEL_BATCH = 40
MODEL_MAX_TOKENS = 5000  # the model's hidden thinking counts too; 1500 cut replies short
_LABEL = re.compile(r'"([^"\s]+)"\s*:\s*"([^"]+)"')
CLASSIFY_LOCK_SECONDS = 600


def normalize(value: str) -> str:
    host = urlparse(value if "//" in value else f"//{value}").hostname or ""
    return host.lower().removeprefix("www.")


def _matches(domain: str, known: set[str]) -> bool:
    return any(domain == k or domain.endswith(f".{k}") for k in known)


def rule_category(domain: str, brand_domain: str = "") -> str | None:
    """The category from rules alone, or None when a model has to decide."""
    if brand_domain and (domain == brand_domain or domain.endswith(f".{brand_domain}")):
        return C.BRAND
    return known_type(domain)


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


def _shown(category: str) -> str:
    """The type shown for a stored one: a company's own site counts as a brand."""
    return C.BRAND if category == C.VENDORS else category


def categorise(
    domains: list[str], brand_domains: set[str], rival_domains: frozenset[str] = frozenset()
) -> tuple[dict[str, str | None], list[str]]:
    """Category per domain (None while unknown) and the domains still needing the model.
    "brand" is any company's own site: the brand's, and those stored as "vendors". The brand's
    tracked competitors are "competitors", for this brand only."""
    known = _known_categories(domains)
    out: dict[str, str | None] = {}
    pending: list[str] = []
    for d in domains:
        if any(d == b or d.endswith(f".{b}") for b in brand_domains):
            out[d] = C.BRAND
        elif _matches(d, set(rival_domains)):
            out[d] = COMPETITORS
        elif (rule := rule_category(d)) is not None:
            out[d] = _shown(rule)
        elif d in known:
            out[d] = _shown(known[d])
        else:
            out[d] = None
            pending.append(d)
    return out, pending


def _model_prompt(domains: list[str]) -> str:
    allowed = ", ".join(sorted(CATEGORIES - {C.BRAND}))
    listing = "\n".join(domains)
    return (
        "Classify each website domain into exactly one category by what kind of site it is.\n"
        f"Allowed categories: {allowed}.\n"
        "- reviews: sites whose main purpose is customer, software or employer reviews\n"
        "- marketplaces: marketplaces where many sellers list products or services, and app stores\n"
        "- directories: business directories, listings, startup databases, find-alternatives sites\n"
        "- news: news outlets, magazines and trade publications\n"
        "- research: analyst firms, market research, statistics and benchmark publishers\n"
        "- social: social networks\n"
        "- forums: forums, Q&A sites and online communities\n"
        "- video: video and streaming platforms\n"
        "- blogs: independent blogs, personal sites, newsletters, third-party roundups and listicles\n"
        "- docs: documentation, API references, help centers and developer hubs\n"
        "- institutional: universities, governments, non-profits and associations, encyclopedias, "
        "academic journals and other reference works\n"
        "- vendors: a company's own site: any business selling its own products or services, "
        "online shops with one seller, and company blogs\n"
        "Every domain gets exactly one of these.\n"
        "Return ONLY a JSON object mapping each domain to its category.\n\n"
        f"Domains:\n{listing}"
    )


def classify_with_model(domains: list[str]) -> dict[str, str]:
    """One batched model call; only answers in the allowed set are kept."""
    from apps.analyzer.pipeline.model_routing import model_for
    from core.llm.client import ask_llm

    batch = domains[:MODEL_BATCH]
    if not batch:
        return {}
    text = ask_llm(
        _model_prompt(batch),
        preferred_provider=model_for("domain_classification"),
        max_tokens=MODEL_MAX_TOKENS,
        purpose="Domain Classification",
    )
    # Read pair by pair, so a reply that was cut off still gives the labels it reached.
    labels = {normalize(d): c.strip().lower() for d, c in _LABEL.findall(text or "")}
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


def categories_for(run, domains: list[str], *, background: bool = True) -> tuple[dict[str, str | None], int]:
    """Category per domain for this brand (None while a model is still labelling it), and how
    many are still being labelled. Unknown domains start classifying in the background."""
    _, categories, pending = _categorised(run, Counter(dict.fromkeys(domains, 1)), set(), background)
    return categories, len(pending)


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
