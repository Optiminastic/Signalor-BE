"""The prompts a brand currently tracks, carried into its next analysis.

Prompts belong to an analysis run. Without this, a re-analysis asked a fresh,
AI-written set (``PROMPTS_PER_RUN``) and the dashboard, which shows the newest
run, replaced the prompts the user had tracked and edited with ones they never
wrote. A new analysis of an existing brand now asks the brand's own prompts.
"""

from __future__ import annotations

from apps.analyzer.models import AnalysisRun, PromptTrack

# At least this many are carried, also on plans that sell fewer: a brand that already
# tracks them keeps them.
MIN_CARRIED_PROMPTS = 12
# The analysis service asks at most this many given prompts (prompt_rank.MAX_PROMPTS).
MAX_CARRIED_PROMPTS = 50


def tracked_prompts(organization, plan_prompts: int = 0) -> list[str]:
    """Up to ``plan_prompts`` (what the owner's plan sells) of the live (not deleted) prompts on the brand's newest run that has any,
    oldest first, de-duplicated. Empty for a brand with no prompts yet."""
    if organization is None:
        return []
    runs = (
        AnalysisRun.objects.filter(organization=organization)
        .order_by("-created_at")
        .values_list("id", flat=True)
    )
    for run_id in runs[:20]:
        texts = list(
            PromptTrack.objects.filter(analysis_run_id=run_id, deleted_at__isnull=True)
            .order_by("created_at", "id")
            .values_list("prompt_text", flat=True)
        )
        if texts:
            limit = min(MAX_CARRIED_PROMPTS, max(MIN_CARRIED_PROMPTS, plan_prompts))
            return _dedupe(texts)[:limit]
    return []


def _dedupe(texts: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for text in texts:
        clean = (text or "").strip()
        key = clean.lower()
        if clean and key not in seen:
            seen.add(key)
            out.append(clean)
    return out
