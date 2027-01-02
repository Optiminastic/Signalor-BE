"""Per-call AI usage meter: which account every LLM call was made for.

``AnalysisRun.llm_cost_usd`` answers "what did this account spend", but only for
work that rides on a run, and only as one number. Growth Agent chat, ticks and
other request-path calls were tied to nobody. This module writes one
``AIUsageEvent`` row per call (account, feature, model, tokens, cost, latency,
outcome; never prompt or response text) so staff can see usage per user.

Who a call belongs to, in order:

1. An explicit attribution: ``attributed(...)``/``for_run(run)`` blocks, or
   ``bind_run``/``unbind`` around an analysis (the same lifecycle as the
   Langfuse run trace in ``tasks.progress``).
2. The authenticated user of the current web request (set by
   ``AIUsageContextMiddleware``; DRF writes its verified user back onto the
   Django request, so this sees the JWT identity).
3. Nobody: recorded with an empty email, so totals still reconcile with the
   provider bill.

Two rules this module keeps:

* **It can never break or slow an AI call.** ``record`` only builds a dict and
  hands it to an in-process buffer; a single daemon thread writes batches. Any
  failure is logged and dropped. Budget enforcement does not read this table.
* **It is off unless enabled** (``AI_USAGE_TRACKING``), so the test suite and
  any process that opts out pay nothing. ``AI_USAGE_SYNC`` writes inline, for
  tests.
"""

from __future__ import annotations

import atexit
import contextlib
import contextvars
import logging
import queue
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass

logger = logging.getLogger("apps")

MAX_PENDING = 20_000  # buffered events; beyond this new ones are dropped, not queued
BATCH_SIZE = 500
FLUSH_SECONDS = 2.0


@dataclass(frozen=True)
class Attribution:
    email: str
    run_id: int | None = None
    feature: str = ""


_actor: contextvars.ContextVar[Attribution | None] = contextvars.ContextVar("ai_usage_actor", default=None)
_request: contextvars.ContextVar[object | None] = contextvars.ContextVar("ai_usage_request", default=None)


# ── Attribution ───────────────────────────────────────────────────────────


@contextlib.contextmanager
def attributed(email: str, *, run_id: int | None = None, feature: str = "") -> Iterator[None]:
    """Attribute every LLM call made inside this block to ``email``."""
    token = _actor.set(Attribution((email or "").strip().lower(), run_id, feature))
    try:
        yield
    finally:
        _actor.reset(token)


def for_run(run, *, feature: str = ""):
    """``attributed`` for an analysis run's owner. A ``None`` run is a no-op."""
    if run is None:
        return contextlib.nullcontext()
    return attributed(getattr(run, "email", "") or "", run_id=getattr(run, "pk", None), feature=feature)


def bind_run(run) -> None:
    """Attribute calls to ``run`` until ``unbind``. Paired with the run trace."""
    _actor.set(Attribution((getattr(run, "email", "") or "").strip().lower(), getattr(run, "pk", None)))


def unbind() -> None:
    _actor.set(None)


def current() -> Attribution | None:
    found = _actor.get()
    if found is not None:
        return found
    request = _request.get()
    user = getattr(request, "user", None) if request is not None else None
    if user is not None and getattr(user, "is_authenticated", False):
        email = (getattr(user, "email", "") or "").strip().lower()
        if email:
            return Attribution(email)
    return None


class AIUsageContextMiddleware:
    """Run each request in its own context so attribution never leaks between
    requests served by the same thread, and expose the request to ``current``."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return contextvars.copy_context().run(self._handle, request)

    def _handle(self, request):
        _request.set(request)
        _actor.set(None)
        return self.get_response(request)


# ── Features ──────────────────────────────────────────────────────────────

# First keyword match wins; checked against the lower-cased purpose label.
FEATURE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("blog", ("blog",)),
    ("github", ("github", "hardener")),
    ("chat", ("chat",)),
    (
        "fixes",
        (
            "fix",
            "enrich",
            "rewrite",
            "answer-block",
            "schema",
            "faq",
            "content-optimisation",
            "geo improvement",
        ),
    ),
    ("competitors", ("competitor",)),
    (
        "visibility",
        ("rank tracker", "prompt track", "ai engine", "probe", "visibility", "perception", "engine"),
    ),
    ("offsite", ("backlink", "outreach", "reddit", "wikipedia")),
)

FEATURE_LABELS = {
    "analysis": "Analyses",
    "visibility": "AI visibility checks",
    "competitors": "Competitors",
    "fixes": "Fixes & content",
    "blog": "Blog posts",
    "chat": "Chat",
    "growth": "Growth Agent",
    "offsite": "Backlinks & off-site",
    "github": "GitHub agent",
    "other": "Other",
}


def feature_for(purpose: str, attribution: Attribution | None) -> str:
    if attribution is not None and attribution.feature:
        return attribution.feature
    label = (purpose or "").lower()
    for feature, needles in FEATURE_RULES:
        if any(n in label for n in needles):
            return feature
    if attribution is not None and attribution.run_id:
        return "analysis"
    return "other"


# ── Recording ─────────────────────────────────────────────────────────────

_pending: queue.SimpleQueue[dict] = queue.SimpleQueue()
_writer_lock = threading.Lock()
_writer: threading.Thread | None = None
_last_drop_warning = 0.0


def _setting(name: str, default):
    try:
        from django.conf import settings

        return getattr(settings, name, default)
    except Exception:  # noqa: BLE001 - settings not configured (scripts)
        return default


def _int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def build_event(
    *, model: str, purpose: str, usage: dict | None, status: str, duration_ms: int, web_search
) -> dict:
    from django.utils import timezone

    who = current()
    usage = usage or {}
    try:
        cost = max(0.0, float(usage.get("cost", 0.0) or 0.0))
    except (TypeError, ValueError):
        cost = 0.0
    return {
        "created_at": timezone.now(),
        "email": (who.email if who else "")[:254],
        "run_id": who.run_id if who else None,
        "feature": feature_for(purpose, who),
        "purpose": (purpose or "").split(" [")[0][:128],
        "model": (model or "")[:96],
        "prompt_tokens": _int(usage.get("prompt_tokens")),
        "completion_tokens": _int(usage.get("completion_tokens")),
        "cached_tokens": _int(usage.get("cached_tokens")),
        "cost_usd": cost,
        "duration_ms": _int(duration_ms),
        "ok": status == "success",
        "web_search": bool(web_search),
    }


def record(**call) -> None:
    """Meter one LLM call. Never raises."""
    global _last_drop_warning
    try:
        if not _setting("AI_USAGE_TRACKING", False):
            return
        event = build_event(**call)
        if _setting("AI_USAGE_SYNC", False):
            _write([event])
            return
        if _pending.qsize() >= MAX_PENDING:
            now = time.monotonic()
            if now - _last_drop_warning > 60:
                _last_drop_warning = now
                logger.warning("AI usage buffer full; dropping events")
            return
        _pending.put(event)
        _ensure_writer()
    except Exception:  # noqa: BLE001 - metering must never affect the call
        logger.warning("AI usage record failed", exc_info=True)


def record_service_totals(run, steps: dict[str, dict], *, prefix: str, feature: str) -> None:
    """Meter AI work a separate service did for ``run``, one event per step. Never raises.

    The service sums its own calls: ``{step: {tokens_in, tokens_out, usd}}``. A run is
    counted once, so saving its results again adds nothing.
    """
    try:
        if not _setting("AI_USAGE_TRACKING", False):
            return
        from django.apps import apps

        metered = apps.get_model("admin_console", "AIUsageEvent").objects
        if metered.filter(run_id=run.pk, purpose__startswith=prefix).exists():
            return
        with for_run(run, feature=feature):
            _write(
                [
                    build_event(
                        model="",
                        purpose=f"{prefix}{step}",
                        usage={
                            "prompt_tokens": used.get("tokens_in"),
                            "completion_tokens": used.get("tokens_out"),
                            "cost": used.get("usd"),
                        },
                        status="success",
                        duration_ms=0,
                        web_search=False,
                    )
                    for step, used in steps.items()
                    if _int(used.get("tokens_in")) or _int(used.get("tokens_out"))
                ]
            )
    except Exception:  # noqa: BLE001 - metering must never affect the analysis
        logger.warning("AI usage totals not recorded for run %s", getattr(run, "pk", "?"), exc_info=True)


def _write(events: list[dict]) -> None:
    if not events:
        return
    try:
        from django.apps import apps
        from django.db import transaction

        model = apps.get_model("admin_console", "AIUsageEvent")
        with transaction.atomic():  # a savepoint when nested: a failure can't poison the caller
            model.objects.bulk_create([model(**e) for e in events], batch_size=BATCH_SIZE)
    except Exception:  # noqa: BLE001
        logger.warning("AI usage write failed (%d event(s) dropped)", len(events), exc_info=True)


def _drain(limit: int = BATCH_SIZE) -> list[dict]:
    batch: list[dict] = []
    while len(batch) < limit:
        try:
            batch.append(_pending.get_nowait())
        except queue.Empty:
            break
    return batch


def flush() -> None:
    """Write everything buffered, in the calling thread."""
    while batch := _drain():
        _write(batch)


def _run_writer() -> None:
    from django.db import close_old_connections

    while True:
        try:
            first = _pending.get(timeout=FLUSH_SECONDS)
        except queue.Empty:
            continue
        batch = [first, *_drain(BATCH_SIZE - 1)]
        close_old_connections()
        _write(batch)


def _ensure_writer() -> None:
    global _writer
    if _writer is not None and _writer.is_alive():
        return
    with _writer_lock:
        if _writer is None or not _writer.is_alive():
            _writer = threading.Thread(target=_run_writer, name="ai-usage-writer", daemon=True)
            _writer.start()


atexit.register(flush)
