"""Is Signalor working right now? Services, the analysis pipeline and the
Growth Agent's own problem checks, in one read-only view for staff."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from statistics import median

from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.analyzer.models import AnalysisRun

from ..models import DailyMetric

TERMINAL = ("complete", "failed")
STUCK_AFTER = timedelta(hours=2)
LIST_LIMIT = 20

OK, WARN, DOWN, UNKNOWN = "ok", "warn", "down", "unknown"


def _service(key: str, label: str, status: str, detail: str, last_seen: datetime | None = None) -> dict:
    return {"key": key, "label": label, "status": status, "detail": detail, "last_seen": last_seen}


def _database() -> dict:
    try:
        start = time.perf_counter()
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        ms = (time.perf_counter() - start) * 1000
    except Exception:  # noqa: BLE001 - reported, never raised
        return _service("database", "Database", DOWN, "Query failed")
    return _service("database", "Database", WARN if ms > 500 else OK, f"Responded in {ms:.0f} ms")


def _cache() -> dict:
    try:
        cache.set("admin_console:health", "ok", 10)
        ok = cache.get("admin_console:health") == "ok"
    except Exception:  # noqa: BLE001
        return _service("cache", "Cache (Redis)", DOWN, "Unreachable")
    return _service(
        "cache", "Cache (Redis)", OK if ok else WARN, "Read and write work" if ok else "Write not readable"
    )


def _worker() -> dict:
    try:
        from apps.analyzer.health import analysis_worker_health

        result = analysis_worker_health()
    except Exception:  # noqa: BLE001
        return _service("analysis_worker", "Analysis worker", UNKNOWN, "Health check failed to run")
    if result["ok"]:
        n = result["workers"]
        detail = result["detail"] if n == 0 else f"{n} worker{'s' if n != 1 else ''} consuming"
        return _service("analysis_worker", "Analysis worker", OK, detail)
    return _service("analysis_worker", "Analysis worker", DOWN, result["detail"])


def _heartbeat(key: str, label: str, cache_key: str, warn_after: timedelta, down_after: timedelta) -> dict:
    try:
        raw = cache.get(cache_key)
    except Exception:  # noqa: BLE001
        return _service(key, label, UNKNOWN, "Cache unreachable")
    last = parse_datetime(raw) if raw else None
    if last is None:
        return _service(key, label, UNKNOWN, "No heartbeat recorded (not running, or cache was cleared)")
    age = timezone.now() - last
    status = DOWN if age > down_after else WARN if age > warn_after else OK
    return _service(key, label, status, f"Last ran {_ago(age)}", last)


def _nightly_metrics() -> dict:
    latest = DailyMetric.objects.order_by("-computed_at").values_list("computed_at", flat=True).first()
    if latest is None:
        return _service("console_metrics", "Nightly metrics job", UNKNOWN, "Has never run")
    age = timezone.now() - latest
    status = DOWN if age > timedelta(hours=60) else WARN if age > timedelta(hours=36) else OK
    return _service("console_metrics", "Nightly metrics job", status, f"Last ran {_ago(age)}", latest)


def _ago(age: timedelta) -> str:
    minutes = int(age.total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 120:
        return f"{minutes} min ago"
    hours = minutes // 60
    return f"{hours} h ago" if hours < 48 else f"{hours // 24} days ago"


def services() -> list[dict]:
    from apps.drip.scheduler import HEARTBEAT_CACHE_KEY as DRIP_KEY
    from apps.growth_agent.services.scheduling.round import HEARTBEAT_KEY as GROWTH_KEY

    return [
        _database(),
        _cache(),
        _worker(),
        _heartbeat(
            "drip_scheduler", "Email drip scheduler", DRIP_KEY, timedelta(minutes=15), timedelta(hours=1)
        ),
        _heartbeat(
            "growth_scheduler",
            "Growth Agent scheduler",
            GROWTH_KEY,
            timedelta(minutes=45),
            timedelta(hours=3),
        ),
        _nightly_metrics(),
    ]


def _run_row(run) -> dict:
    org = run.organization
    return {
        "slug": run.slug,
        "email": run.email,
        "brand": (org.name if org else "") or run.brand_name or run.url,
        "status": run.status,
        "phase": run.phase,
        "progress": run.progress,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
        "error": (run.error_message or "")[:300],
    }


def pipeline() -> dict:
    now = timezone.now()
    day = AnalysisRun.objects.filter(created_at__gte=now - timedelta(days=1))
    counts = {s: 0 for s in ("pending", "crawling", "analyzing", "scoring", "complete", "failed")}
    for status in day.values_list("status", flat=True):
        counts[status] = counts.get(status, 0) + 1
    finished = counts["complete"] + counts["failed"]

    week = AnalysisRun.objects.filter(created_at__gte=now - timedelta(days=7))
    durations = [
        (updated - created).total_seconds() / 60
        for created, updated in week.filter(status="complete").values_list("created_at", "updated_at")[:2000]
    ]
    light = (
        "slug",
        "email",
        "brand_name",
        "url",
        "status",
        "phase",
        "progress",
        "created_at",
        "updated_at",
        "error_message",
        "organization__name",
    )
    stuck = (
        week.exclude(status__in=TERMINAL)
        .filter(created_at__lt=now - STUCK_AFTER)
        .select_related("organization")
        .only(*light)
        .order_by("created_at")[:LIST_LIMIT]
    )
    failures = (
        week.filter(status="failed").select_related("organization").only(*light).order_by("-created_at")
    )
    return {
        "last_24h": counts,
        "failure_rate_24h": round(counts["failed"] / finished * 100, 1) if finished else None,
        "median_minutes_7d": round(median(durations), 1) if durations else None,
        "failed_7d": failures.count(),
        "stuck": [_run_row(r) for r in stuck],
        "recent_failures": [_run_row(r) for r in failures[:LIST_LIMIT]],
    }


def growth_problems() -> list[dict]:
    try:
        from apps.growth_agent.services.scheduling.health import problems

        return [{"key": p.key, "message": p.message} for p in problems()]
    except Exception:  # noqa: BLE001 - the checker failing is itself worth showing
        return [{"key": "checker", "message": "The Growth Agent health check could not run."}]


def system_health() -> dict:
    svc = services()
    order = {DOWN: 0, WARN: 1, UNKNOWN: 2, OK: 3}
    worst = min((s["status"] for s in svc), key=lambda s: order[s])
    return {
        "checked_at": timezone.now(),
        "overall": worst,
        "services": svc,
        "pipeline": pipeline(),
        "growth_problems": growth_problems(),
    }
