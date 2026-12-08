"""Alert rules over the console's own selectors, and the open/resolve cycle.

Each rule returns ``Finding``s; ``evaluate`` opens an alert for a new key,
refreshes an open one, and resolves open alerts whose condition no longer
holds. Rules are deterministic thresholds, never a model. A rule that errors is
skipped (and logged) so one broken check cannot silence the rest.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone

from ..models import AdminAlert

logger = logging.getLogger("apps")

FAILURE_RATE_CRITICAL = 25.0  # % of finished analyses in 24h
FAILURE_RATE_MIN_RUNS = 4
REPEAT_BLOCKS = 3  # one customer blocked this often in 24h is worth a conversation


@dataclass(frozen=True)
class Finding:
    key: str
    kind: str
    severity: str
    title: str
    detail: str = ""
    link: str = ""


def _services() -> list[Finding]:
    from ..selectors.health import services

    out = []
    for s in services():
        if s["status"] in ("down", "warn"):
            out.append(
                Finding(
                    f"service:{s['key']}",
                    "service",
                    "critical" if s["status"] == "down" else "warning",
                    f"{s['label']} is {'down' if s['status'] == 'down' else 'degraded'}",
                    s["detail"],
                    "/health",
                )
            )
    return out


def _pipeline() -> list[Finding]:
    from ..selectors.health import pipeline

    p = pipeline()
    out = []
    if p["stuck"]:
        n = len(p["stuck"])
        out.append(
            Finding(
                "pipeline:stuck",
                "pipeline",
                "warning",
                f"{n} analysis run(s) stuck for over 2 hours",
                "They will not finish on their own. Stop them from System health so customers can re-run.",
                "/health",
            )
        )
    finished = p["last_24h"].get("complete", 0) + p["last_24h"].get("failed", 0)
    rate = p["failure_rate_24h"]
    if rate is not None and finished >= FAILURE_RATE_MIN_RUNS and rate >= FAILURE_RATE_CRITICAL:
        out.append(
            Finding(
                "pipeline:failure_rate",
                "pipeline",
                "critical",
                f"{rate}% of analyses failed in the last 24 hours",
                f"{p['last_24h'].get('failed', 0)} of {finished} finished runs failed.",
                "/health",
            )
        )
    return out


def _providers() -> list[Finding]:
    from .providers import balances

    out = []
    for b in balances()["providers"]:
        if b["status"] in ("down", "warn"):
            out.append(
                Finding(
                    f"provider:{b['key']}",
                    "provider",
                    "critical" if b["status"] == "down" else "warning",
                    f"{b['label']} credit is {'exhausted' if b['status'] == 'down' else 'running low'}",
                    b["summary"],
                    "/providers",
                )
            )
    return out


def _growth() -> list[Finding]:
    from ..selectors.health import growth_problems

    return [
        Finding(f"growth:{g['key']}", "growth", "warning", "Growth Agent problem", g["message"], "/growth")
        for g in growth_problems()
    ]


def _billing() -> list[Finding]:
    from ..selectors.money import revenue

    return [
        Finding(
            f"billing:past_due:{p['email']}",
            "billing",
            "warning",
            f"Renewal failed for {p['email']}",
            f"{p['plan_label']} is {p['status'].replace('_', ' ')}.",
            f"/users/{p['email']}",
        )
        for p in revenue(months=6)["payment_problems"]
    ]


def _customers() -> list[Finding]:
    from apps.accounts.models import LimitBlockEvent

    from ..selectors.money import costs_and_margin

    out = []
    losing = [a for a in costs_and_margin(30)["accounts"] if a["margin_gbp"] < 0 and a["revenue_gbp"] > 0]
    if losing:
        out.append(
            Finding(
                "margin:negative",
                "margin",
                "warning",
                f"{len(losing)} paying customer(s) cost more than they pay",
                "Over the last 30 days. Worst: " + ", ".join(a["email"] for a in losing[:3]),
                "/costs",
            )
        )
    since = timezone.now() - timedelta(hours=24)
    counts: dict[str, int] = {}
    for email in LimitBlockEvent.objects.filter(created_at__gte=since).values_list("email", flat=True):
        counts[email] = counts.get(email, 0) + 1
    repeat = sorted((e for e, n in counts.items() if n >= REPEAT_BLOCKS), key=lambda e: -counts[e])
    if repeat:
        out.append(
            Finding(
                "blocks:repeat",
                "blocks",
                "info",
                f"{len(repeat)} customer(s) keep hitting their limits",
                "Blocked 3+ times in 24 hours: " + ", ".join(repeat[:3]),
                "/blocks",
            )
        )
    return out


def _ai_spikes() -> list[Finding]:
    from ..selectors.ai_usage import SPIKE_MULTIPLIER, spikes

    out = []
    for email, s in sorted(spikes().items(), key=lambda kv: -kv[1]["last_24h_usd"]):
        if s["baseline_daily_usd"] > 0:
            detail = (
                f"${s['last_24h_usd']:.2f} in the last 24 hours, against about "
                f"${s['baseline_daily_usd']:.2f} on a usual day ({SPIKE_MULTIPLIER:g}x or more)."
            )
        else:
            detail = f"${s['last_24h_usd']:.2f} in the last 24 hours, with no earlier usage to compare against."
        out.append(
            Finding(
                f"ai_spike:{email}",
                "ai_usage",
                "warning",
                f"AI spend spiked for {email}",
                detail,
                f"/ai-usage/{email}",
            )
        )
    return out


RULES = (_services, _pipeline, _providers, _growth, _billing, _customers, _ai_spikes)


def findings() -> list[Finding]:
    found: list[Finding] = []
    for rule in RULES:
        try:
            found.extend(rule())
        except Exception:  # noqa: BLE001 - one broken rule must not stop the others
            logger.exception("admin alert rule %s failed", rule.__name__)
    return found


def evaluate(found: list[Finding] | None = None, *, notify: bool = True) -> dict:
    """Sync open alerts with current findings. Returns counts."""
    found = findings() if found is None else found
    now = timezone.now()
    keys = {f.key for f in found}
    opened: list[AdminAlert] = []
    refreshed = 0
    for f in found:
        updated = AdminAlert.objects.filter(key=f.key, resolved_at__isnull=True).update(
            last_seen_at=now, severity=f.severity, title=f.title[:200], detail=f.detail, link=f.link[:300]
        )
        if updated:
            refreshed += updated
            continue
        try:
            with transaction.atomic():
                opened.append(
                    AdminAlert.objects.create(
                        key=f.key[:120],
                        kind=f.kind,
                        severity=f.severity,
                        title=f.title[:200],
                        detail=f.detail,
                        link=f.link[:300],
                    )
                )
        except IntegrityError:  # a concurrent run opened it first
            refreshed += 1
    resolved = (
        AdminAlert.objects.filter(resolved_at__isnull=True).exclude(key__in=keys).update(resolved_at=now)
    )
    if notify and opened:
        _notify(opened)
    return {"opened": len(opened), "refreshed": refreshed, "resolved": resolved, "open": len(keys)}


def _notify(alerts: list[AdminAlert], *, http=None) -> None:
    worth = [a for a in alerts if a.severity in ("critical", "warning")]
    if not worth:
        return
    sent = False
    recipients = [e for e in getattr(settings, "ADMIN_CONSOLE_ALERT_EMAILS", []) if e]
    if recipients:
        lines = [f"[{a.get_severity_display()}] {a.title}\n  {a.detail}" for a in worth]
        try:
            send_mail(
                f"Signalor console: {len(worth)} new alert(s)",
                "\n\n".join(lines) + "\n\nOpen the staff console to review.",
                None,
                recipients,
            )
            sent = True
        except Exception:  # noqa: BLE001 - an email failure must never stop the checker
            logger.exception("admin alert email failed")
    sent = _notify_slack(worth, http=http) or sent
    if sent:
        AdminAlert.objects.filter(pk__in=[a.pk for a in worth]).update(notified_at=timezone.now())


SLACK_ICON = {"critical": ":red_circle:", "warning": ":large_orange_circle:"}


def _notify_slack(alerts: list[AdminAlert], *, http=None) -> bool:
    """Post to a Slack incoming webhook. The URL is a secret: never logged."""
    url = getattr(settings, "ADMIN_CONSOLE_SLACK_WEBHOOK_URL", "")
    if not url:
        return False
    import requests

    post = http or requests.post
    text = "\n".join(f"{SLACK_ICON.get(a.severity, '')} *{a.title}*  {a.detail}".strip() for a in alerts)
    try:
        response = post(
            url, json={"text": f"Signalor console: {len(alerts)} new alert(s)\n{text}"}, timeout=5
        )
        response.raise_for_status()
        return True
    except Exception as exc:  # noqa: BLE001 - Slack being down must never stop the checker
        logger.warning("admin alert Slack post failed: %s", type(exc).__name__)
        return False


def acknowledge(alert_id: int, actor_email: str) -> AdminAlert | None:
    alert = AdminAlert.objects.filter(pk=alert_id).first()
    if alert is None:
        return None
    if not alert.acknowledged_at:
        alert.acknowledged_at = timezone.now()
        alert.acknowledged_by = actor_email
        alert.save(update_fields=["acknowledged_at", "acknowledged_by"])
    return alert
