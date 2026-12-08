"""Growth Agent across all brands: is it running, what is waiting, what came back."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from apps.growth_agent.models import GrowthAction, GrowthProgram, OutreachThread

STALE_AFTER = timedelta(minutes=45)  # same threshold as growth_agent.services.scheduling.health
ATTENTION_STATES = ("awaiting_approval", "approved", "needs_reconciliation", "failed")


def growth_overview() -> dict:
    now = timezone.now()
    d7, d30 = now - timedelta(days=7), now - timedelta(days=30)

    programs = list(GrowthProgram.objects.select_related("organization").order_by("-created_at")[:500])
    ids = [p.organization_id for p in programs]

    by_org: dict[int, dict[str, int]] = defaultdict(dict)
    for org_id, state, n in (
        GrowthAction.objects.filter(organization_id__in=ids, state__in=ATTENTION_STATES)
        .values_list("organization_id", "state")
        .annotate(n=Count("id"))
    ):
        by_org[org_id][state] = n

    sent_by_org = dict(
        OutreachThread.objects.filter(created_at__gte=d30)
        .values_list("task__cycle__program__organization_id")
        .annotate(n=Count("id"))
    )
    replied_by_org = dict(
        OutreachThread.objects.filter(created_at__gte=d30, status=OutreachThread.Status.REPLIED)
        .values_list("task__cycle__program__organization_id")
        .annotate(n=Count("id"))
    )

    rows = []
    status_counts: dict[str, int] = defaultdict(int)
    for p in programs:
        status_counts[p.status] += 1
        running = p.status == GrowthProgram.Status.ACTIVE and not p.kill_switch
        stale = running and (p.last_tick_at is None or now - p.last_tick_at > STALE_AFTER)
        org = p.organization
        waiting = by_org.get(p.organization_id, {})
        rows.append(
            {
                "brand": org.name or org.slug,
                "slug": org.slug,
                "owner_email": org.owner_email,
                "status": p.status,
                "kill_switch": p.kill_switch,
                "last_tick_at": p.last_tick_at,
                "stale": stale,
                "awaiting_approval": waiting.get("awaiting_approval", 0),
                # Already approved: these go out at the next round once the switch is off.
                "approved_waiting": waiting.get("approved", 0),
                "needs_reconciliation": waiting.get("needs_reconciliation", 0),
                "failed": waiting.get("failed", 0),
                "outreach_30d": sent_by_org.get(p.organization_id, 0),
                "replies_30d": replied_by_org.get(p.organization_id, 0),
                "created_at": p.created_at,
            }
        )
    # Problems first: stale, then unknown outcomes, then failures, then queue size.
    rows.sort(
        key=lambda r: (not r["stale"], -r["needs_reconciliation"], -r["failed"], -r["awaiting_approval"])
    )

    actions = GrowthAction.objects.all()
    states = dict(actions.values_list("state").annotate(n=Count("id")))
    week = actions.filter(updated_at__gte=d7)
    threads = OutreachThread.objects.filter(created_at__gte=d30)
    sent = threads.count()
    replied = threads.filter(status=OutreachThread.Status.REPLIED).count()
    by_kind = [
        {
            "kind": kind,
            "label": GrowthAction.Kind(kind).label if kind in GrowthAction.Kind.values else kind,
            "succeeded": s,
            "failed": f,
        }
        for kind, s, f in week.values_list("kind")
        .annotate(s=Count("id", filter=Q(state="succeeded")), f=Count("id", filter=Q(state="failed")))
        .values_list("kind", "s", "f")
    ]

    return {
        "programs": {
            "total": len(programs),
            "by_status": dict(status_counts),
            "running": sum(1 for r in rows if r["status"] == "active" and not r["kill_switch"]),
            "kill_switched": sum(1 for r in rows if r["kill_switch"]),
            "stale": sum(1 for r in rows if r["stale"]),
        },
        "actions": {
            "awaiting_approval": states.get("awaiting_approval", 0),
            "approved_waiting_to_send": states.get("approved", 0),
            "needs_reconciliation": states.get("needs_reconciliation", 0),
            "failed_total": states.get("failed", 0),
            "succeeded_7d": week.filter(state="succeeded").count(),
            "failed_7d": week.filter(state="failed").count(),
            "by_kind_7d": by_kind,
        },
        "outreach_30d": {
            "sent": sent,
            "replied": replied,
            "opted_out": threads.filter(status=OutreachThread.Status.OPTED_OUT).count(),
            "reply_rate": round(replied / sent * 100, 1) if sent else None,
        },
        "rows": rows,
    }
