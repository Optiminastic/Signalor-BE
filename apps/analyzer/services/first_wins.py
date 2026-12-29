"""First 3 off-page wins: a free quick look at the sites AI cites for your buying prompts.

Takes the brand's top 3 buying-intent prompts and asks ChatGPT and Perplexity each one, then
reads the sites those answers cite instead of the brand. The answers are stored like any other
prompt result, so the sites also land in Citation Gaps with nothing extra to wire up.

It costs the customer no credits and sits behind no paywall. It cannot be farmed for free
answers: only the brand's own existing prompts are asked, and an engine that already answered
a prompt is never asked again.
"""

from __future__ import annotations

import logging
import threading

from django.core.cache import cache
from django.db import close_old_connections

from ..models import PromptTrack

logger = logging.getLogger("apps")

PEEK_ENGINES = ["perplexity", "chatgpt"]
PEEK_PROMPTS = 3
PEEK_WINS = 3
LOCK_SECONDS = 5 * 60


def _lock_key(run) -> str:
    return f"first-wins:run:{run.pk}"


def buying_prompts(run) -> list[PromptTrack]:
    """The top buying-intent prompts; other top prompts fill in when there are fewer than 3."""
    live = run.prompt_tracks.filter(deleted_at__isnull=True)
    picks = list(
        live.filter(intent=PromptTrack.SearchIntent.TRANSACTIONAL).order_by("-score", "id")[:PEEK_PROMPTS]
    )
    if len(picks) < PEEK_PROMPTS:
        rest = live.exclude(pk__in=[t.pk for t in picks]).order_by("-score", "id")
        picks += list(rest[: PEEK_PROMPTS - len(picks)])
    return picks


def _answered_engines(track: PromptTrack) -> set[str]:
    """Engines that gave a real answer. A row with no text is an outage, not an answer."""
    rows = track.results.exclude(response_text="").values_list("engine", flat=True)
    return set(rows) & set(PEEK_ENGINES)


def _missing_engines(track: PromptTrack) -> list[str]:
    answered = _answered_engines(track)
    return [engine for engine in PEEK_ENGINES if engine not in answered]


def _ask(run, track: PromptTrack, engines: list[str]) -> None:
    from ..pipeline.citations import competitor_hosts_for_run, host_of, persist_prompt_result
    from ..pipeline.prompt_tracker import fire_prompt_across_engines

    results = fire_prompt_across_engines(
        track.prompt_text,
        run.brand_name or "",
        run.url,
        runs=1,
        allowed_engines=engines,
    )
    brand_host, rival_hosts = host_of(run.url), competitor_hosts_for_run(run)
    for result in results:
        persist_prompt_result(track, result, brand_host, rival_hosts)


def run_peek(run) -> None:
    """Ask each buying prompt the engines that have not answered it yet. A failure skips that prompt."""
    for track in buying_prompts(run):
        engines = _missing_engines(track)
        if not engines:
            continue
        try:
            _ask(run, track, engines)
        except Exception:
            logger.warning("first_wins: prompt %s failed for run %s", track.pk, run.pk, exc_info=True)


def start_peek(run) -> bool:
    """Start the peek in the background unless one is already running. True when it started."""
    if not cache.add(_lock_key(run), 1, LOCK_SECONDS):
        return False

    def work() -> None:
        close_old_connections()
        try:
            run_peek(run)
        finally:
            cache.delete(_lock_key(run))
            close_old_connections()

    threading.Thread(target=work, daemon=True).start()
    return True


def _prompt_state(track: PromptTrack) -> dict:
    return {
        "id": track.pk,
        "text": track.prompt_text,
        "buying_intent": track.intent == PromptTrack.SearchIntent.TRANSACTIONAL,
        "answered_by": sorted(_answered_engines(track)),
    }


def _wins(run) -> list[dict]:
    from .citation_gaps import report_for_run

    return report_for_run(run, verify=False)["targets"][:PEEK_WINS]


def peek_state(run) -> dict:
    """Where the peek stands and, once answers are in, the sites to go after first.

    status: ``empty`` (no prompts yet), ``running``, ``ready`` (every prompt answered by both
    engines) or ``partial`` (idle, with some answers missing: an engine failed, or it never ran).
    """
    picks = buying_prompts(run)
    prompts = [_prompt_state(t) for t in picks]
    if not picks:
        status = "empty"
    elif cache.get(_lock_key(run)):
        status = "running"
    elif all(not _missing_engines(t) for t in picks):
        status = "ready"
    else:
        status = "partial"
    answered = any(p["answered_by"] for p in prompts)
    return {
        "status": status,
        "engines": PEEK_ENGINES,
        "prompts": prompts,
        "wins": _wins(run) if answered else [],
    }
