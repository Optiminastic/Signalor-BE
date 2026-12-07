"""Who keeps hitting a plan limit or the AI budget."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta

from django.db.models import Count, Max
from django.utils import timezone

from apps.accounts.models import LimitBlockEvent


def _row(e: LimitBlockEvent) -> dict:
    return {
        "email": e.email,
        "limit_key": e.limit_key,
        "label": e.get_limit_key_display(),
        "message": e.message,
        "created_at": e.created_at,
    }


def blocks(days: int = 30, limit_key: str = "", q: str = "", page: int = 1, size: int = 50) -> dict:
    since = timezone.now() - timedelta(days=days)
    qs = LimitBlockEvent.objects.filter(created_at__gte=since)
    by_key = {k: n for k, n in qs.values_list("limit_key").annotate(n=Count("id"))}
    if limit_key:
        qs = qs.filter(limit_key=limit_key)
    if q:
        qs = qs.filter(email__icontains=q.strip().lower())
    accounts = qs.values("email").annotate(n=Count("id"), last=Max("created_at")).order_by("-n", "-last")[:25]
    keys_per_account: dict[str, Counter] = defaultdict(Counter)
    emails = [a["email"] for a in accounts]
    for email, key in qs.filter(email__in=emails).values_list("email", "limit_key"):
        keys_per_account[email][key] += 1
    labels = dict(LimitBlockEvent.Limit.choices)
    total = qs.count()
    start = (page - 1) * size
    return {
        "days": days,
        "total": total,
        "by_limit": [{"key": k, "label": labels.get(k, k), "count": by_key.get(k, 0)} for k in labels],
        "top_accounts": [
            {
                "email": a["email"],
                "count": a["n"],
                "last": a["last"],
                "limits": [labels.get(k, k) for k, _ in keys_per_account[a["email"]].most_common()],
            }
            for a in accounts
        ],
        "page": page,
        "page_size": size,
        "results": [_row(e) for e in qs.order_by("-created_at")[start : start + size]],
    }


def blocks_for(email: str, limit: int = 20) -> list[dict]:
    return [
        _row(e) for e in LimitBlockEvent.objects.filter(email=email.lower()).order_by("-created_at")[:limit]
    ]
