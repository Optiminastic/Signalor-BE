"""One marketplace site for one brand: the listing, how AI used it, and similar sites.

"How AI used it" is counted from the brand's own tracked answers, the same ones
behind the "AI cites this site" badge. A site AI hasn't used says so: the page
never implies a benefit we didn't observe.
"""

from __future__ import annotations

from collections import Counter

from django.db.models import Q

from . import marketplace

MAX_PROMPTS = 10
MAX_PAGES = 3
SIMILAR = 3


def _answers_citing(run, domain: str):
    """The brand's tracked answers that cite this domain, each once, with their pages."""
    from apps.analyzer.models import PromptCitation

    rows = (
        PromptCitation.objects.filter(
            Q(domain__iexact=domain) | Q(domain__iexact=f"www.{domain}"),
            prompt_result__prompt_track__analysis_run=run,
            prompt_result__prompt_track__deleted_at__isnull=True,
        )
        .select_related("prompt_result__prompt_track")
        .order_by("id")
    )
    answers: dict[int, object] = {}
    pages: Counter = Counter()
    for citation in rows:
        answers[citation.prompt_result_id] = citation.prompt_result
        if (citation.url or "").startswith(("http://", "https://")):
            pages[citation.url] += 1
    return list(answers.values()), pages


def evidence(run, domain: str) -> dict:
    """Which prompts AI answered using this site, and who it named in those answers."""
    from .citation_gaps import _rival_aliases, _rivals_named

    answers, pages = _answers_citing(run, domain)
    rivals = _rival_aliases(run) if answers else []
    prompts: dict[int, dict] = {}
    for answer in answers:
        track = answer.prompt_track
        row = prompts.setdefault(
            track.id,
            {
                "id": track.id,
                "prompt": track.prompt_text or "",
                "answers": 0,
                "named_you": 0,
                "rivals": set(),
            },
        )
        row["answers"] += 1
        row["named_you"] += int(bool(answer.brand_mentioned))
        row["rivals"] |= _rivals_named(rivals, answer.response_text or "")
    ordered = sorted(prompts.values(), key=lambda r: (-r["answers"], r["prompt"]))
    return {
        "answers": len(answers),
        "prompts_total": len(ordered),
        "named_you": sum(r["named_you"] for r in ordered),
        "prompts": [{**r, "rivals": sorted(r["rivals"], key=str.lower)} for r in ordered[:MAX_PROMPTS]],
        "pages": [url for url, _ in pages.most_common(MAX_PAGES)],
    }


def _similar(domain: str, tags: set[str], best: dict, cited: set[str]) -> list[dict]:
    """Sites sharing the most niches with this one, then the highest authority. Empty without a match."""

    def shared(product) -> int:
        return len(tags & {str(t).strip().lower() for t in (product.niche_tags or [])})

    pool = [(shared(p), p, price, d) for d, (p, price) in best.items() if d != domain]
    pool = [row for row in pool if row[0]]
    pool.sort(key=lambda row: (-row[0], -(row[1].domain_authority or 0), row[3]))
    return [marketplace.listing_row(p, price, ai_cited=d in cited) for _, p, price, d in pool[:SIMILAR]]


def site_detail(run, raw_domain: str, *, ai_cited: set[str]) -> dict | None:
    """Everything on a site's page, or None when we don't sell it."""
    domain = marketplace.bare_domain(raw_domain)
    best = marketplace.catalogue()
    if domain not in best:
        return None
    product, price = best[domain]
    tags = {str(t).strip().lower() for t in (product.niche_tags or []) if str(t).strip()}
    return {
        "site": marketplace.listing_row(product, price, ai_cited=domain in ai_cited),
        "evidence": evidence(run, domain),
        "similar": _similar(domain, tags, best, ai_cited),
    }
