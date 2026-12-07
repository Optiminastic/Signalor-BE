"""Customer referrals and the partner (affiliate) programme.

Partner payout details (bank, wallet, PayPal) are never read here: the console
shows what is owed, not where to send it. Payouts stay in Django admin.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Max, Q, Sum
from django.utils import timezone

from apps.partners.models import Partner, PartnerAttribution, PartnerCommission, PartnerPayout
from apps.referrals.models import Referral, ReferralCode, ReferralReward

LIST_LIMIT = 25


def _money(rows) -> list[dict]:
    """[(currency, amount)] → [{"currency", "amount"}], largest first; never mixed into one number."""
    out = [{"currency": (c or "").upper(), "amount": float(a or 0)} for c, a in rows if a]
    return sorted(out, key=lambda r: -r["amount"])


def referrals_summary() -> dict:
    now = timezone.now()
    d30 = now - timedelta(days=30)
    statuses = dict(Referral.objects.values_list("status").annotate(n=Count("id")))
    total = sum(statuses.values())
    rewards = dict(ReferralReward.objects.values_list("status").annotate(n=Count("id")))
    top = (
        Referral.objects.values("referrer_email")
        .annotate(total=Count("id"), paid=Count("id", filter=Q(status="paid")), last=Max("created_at"))
        .order_by("-paid", "-total")[:LIST_LIMIT]
    )
    recent = Referral.objects.order_by("-created_at").values(
        "referrer_email", "referee_email", "status", "created_at", "paid_at"
    )[:LIST_LIMIT]
    return {
        "codes": ReferralCode.objects.count(),
        "referrals": {
            "total": total,
            "last_30d": Referral.objects.filter(created_at__gte=d30).count(),
            "pending": statuses.get("pending", 0),
            "paid": statuses.get("paid", 0),
            "cancelled": statuses.get("cancelled", 0),
            "conversion_pct": round(statuses.get("paid", 0) / total * 100, 1) if total else None,
        },
        "rewards": {
            "pending": rewards.get("pending", 0),
            "applied": rewards.get("applied", 0),
            "revoked": rewards.get("revoked", 0),
            "stuck_refunds": ReferralReward.objects.filter(refund_attempts__gt=0, status="pending").count(),
        },
        "top_referrers": list(top),
        "recent": list(recent),
    }


def partners_summary() -> dict:
    now = timezone.now()
    partners = list(
        Partner.objects.only("id", "email", "name", "code", "commission_percent", "status", "created_at")
    )
    ids = [p.id for p in partners]

    owed: dict[int, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for pid, cur, amount in (
        PartnerCommission.objects.filter(partner_id__in=ids, status="pending")
        .values_list("partner_id", "currency")
        .annotate(t=Sum("commission_amount"))
    ):
        owed[pid][cur] += amount or 0
    earned = defaultdict(int)
    for pid, n in (
        PartnerCommission.objects.filter(partner_id__in=ids)
        .exclude(status="cancelled")
        .values_list("partner_id")
        .annotate(n=Count("id"))
    ):
        earned[pid] = n
    active_attr = dict(
        PartnerAttribution.objects.filter(partner_id__in=ids, expires_at__gt=now)
        .values_list("partner_id")
        .annotate(n=Count("id"))
    )
    last_payout = dict(
        PartnerPayout.objects.filter(partner_id__in=ids).values_list("partner_id").annotate(at=Max("paid_at"))
    )

    rows = [
        {
            "email": p.email,
            "name": p.name,
            "code": p.code,
            "status": p.status,
            "commission_percent": p.commission_percent,
            "active_attributions": active_attr.get(p.id, 0),
            "paying_referrals": earned.get(p.id, 0),
            "owed": _money(owed[p.id].items()) if p.id in owed else [],
            "last_payout_at": last_payout.get(p.id),
            "created_at": p.created_at,
        }
        for p in partners
    ]
    rows.sort(key=lambda r: (-sum(o["amount"] for o in r["owed"]), -r["paying_referrals"]))
    oldest_pending = (
        PartnerCommission.objects.filter(status="pending")
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    return {
        "total": len(partners),
        "active": sum(1 for p in partners if p.status == "active"),
        "owed": _money(
            PartnerCommission.objects.filter(status="pending")
            .values_list("currency")
            .annotate(t=Sum("commission_amount"))
        ),
        "paid_out": _money(PartnerPayout.objects.values_list("currency").annotate(t=Sum("amount"))),
        "oldest_pending_at": oldest_pending,
        "payouts_due": payouts_due(),
        "rows": rows[:100],
    }


def payouts_due() -> list[dict]:
    """Commissions past the refund window, per partner and currency: what can be paid now."""
    from datetime import timedelta

    from django.db.models import Count
    from django.utils import timezone

    from apps.partners.views import COMMISSION_LOCK_WINDOW_DAYS

    cutoff = timezone.now() - timedelta(days=COMMISSION_LOCK_WINDOW_DAYS)
    groups = (
        PartnerCommission.objects.filter(status="pending", created_at__lt=cutoff)
        .values("partner__code", "partner__name", "partner__payout_method", "currency")
        .annotate(total=Sum("commission_amount"), count=Count("id"))
        .order_by("-total")
    )
    return [
        {
            "code": g["partner__code"],
            "name": g["partner__name"],
            "method": g["partner__payout_method"],
            "currency": g["currency"],
            "amount": float(g["total"] or 0),
            "commissions": g["count"],
        }
        for g in groups
    ]
