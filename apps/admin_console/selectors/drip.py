"""The pricing email drip: who is in it, what was sent, what failed.

Opens and clicks are not stored anywhere, so this reports sends only.
"""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from apps.drip.models import DripSendLog, PricingDripState
from apps.drip.scheduling import MAX_SEND_FAILURES, TOTAL_STEPS


def drip_overview(days: int = 30) -> dict:
    since = timezone.now() - timedelta(days=days)
    states = PricingDripState.objects.all()
    suppressed = dict(states.filter(suppressed=True).values_list("suppressed_reason").annotate(n=Count("id")))
    sends = DripSendLog.objects.filter(sent_at__gte=since)
    per_step = {
        row["step"]: row
        for row in sends.values("step").annotate(
            sent=Count("id", filter=Q(success=True)), failed=Count("id", filter=Q(success=False))
        )
    }
    failing = states.filter(suppressed=False, current_step__lt=TOTAL_STEPS, failure_count__gt=0).order_by(
        "-failure_count", "-updated_at"
    )[:25]
    failures = sends.filter(success=False).select_related("state").order_by("-sent_at")[:25]
    return {
        "days": days,
        "total_steps": TOTAL_STEPS,
        "people": {
            "in_sequence": states.filter(suppressed=False, current_step__lt=TOTAL_STEPS).count(),
            "finished": states.filter(current_step__gte=TOTAL_STEPS).count(),
            "stopped": sum(suppressed.values()),
            "stopped_by_reason": [
                {"reason": r or "unknown", "count": n}
                for r, n in sorted(suppressed.items(), key=lambda x: -x[1])
            ],
            "entered_in_window": states.filter(entered_at__gte=since).count(),
        },
        "steps": [
            {
                "step": n,
                "sent": per_step.get(n, {}).get("sent", 0),
                "failed": per_step.get(n, {}).get("failed", 0),
            }
            for n in range(1, TOTAL_STEPS + 1)
        ],
        "failing": [
            {
                "email": s.email,
                "step": s.current_step,
                "failures": s.failure_count,
                "gives_up_at": MAX_SEND_FAILURES,
                "last_sent_at": s.last_sent_at,
                "updated_at": s.updated_at,
            }
            for s in failing
        ],
        "recent_failures": [
            {"email": f.state.email, "step": f.step, "sent_at": f.sent_at, "error": (f.error or "")[:300]}
            for f in failures
        ],
    }


def drip_for(email: str) -> dict | None:
    state = PricingDripState.objects.filter(email__iexact=email).first()
    if state is None:
        return None
    return {
        "current_step": state.current_step,
        "total_steps": TOTAL_STEPS,
        "entered_at": state.entered_at,
        "suppressed": state.suppressed,
        "suppressed_reason": state.suppressed_reason,
        "sends": [
            {
                "step": s.step,
                "subject": s.subject[:200],
                "sent_at": s.sent_at,
                "success": s.success,
                "error": (s.error or "")[:300],
            }
            for s in state.sends.order_by("-sent_at")[:20]
        ],
    }
