"""CSV exports of the console's lists. Same filters as the pages, capped rows.

Cells that a spreadsheet would run as a formula (= + - @ tab CR) are prefixed
with a quote, so an email or brand name cannot become a formula on open.
Partner payout details, tokens and passwords are never in any dataset.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterable
from datetime import timedelta

from django.utils import timezone

MAX_ROWS = 10_000
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(v) for v in value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    text = str(value)
    if text.startswith(_FORMULA_START) and not _is_number(text):
        return "'" + text
    return text


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def to_csv(header: list[str], rows: Iterable[list]) -> tuple[str, int]:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    count = 0
    for row in rows:
        if count >= MAX_ROWS:
            break
        writer.writerow([_cell(v) for v in row])
        count += 1
    return buf.getvalue(), count


def users(params) -> tuple[list[str], Iterable[list]]:
    from ..selectors import users as users_selector

    rows = users_selector.filter_and_sort(
        users_selector.build_roster(),
        q=params.get("q", "")[:200],
        plan=params.get("plan", ""),
        status=params.get("status", ""),
        account_type=params.get("account_type", ""),
        flag=params.get("flag", ""),
        sort=params.get("sort", "signed_up"),
        descending=params.get("order", "desc") != "asc",
    )
    header = [
        "email",
        "name",
        "plan",
        "subscription_status",
        "account_type",
        "signed_up_at",
        "last_active_at",
        "brands",
        "analyses_30d",
        "llm_spend_30d_usd",
        "ai_budget_usd",
        "ai_budget_pct",
        "overrides",
        "internal",
    ]
    return header, (
        [
            r.email,
            r.name,
            r.plan_label,
            r.subscription_status,
            r.account_type,
            r.signed_up_at,
            r.last_active_at,
            r.brands,
            r.analyses_30d,
            r.llm_spend_30d,
            r.ai_budget_usd,
            r.ai_budget_pct,
            r.overrides,
            r.is_internal,
        ]
        for r in rows
    )


def brands(params) -> tuple[list[str], Iterable[list]]:
    from ..selectors import brands as brands_selector

    data = brands_selector.list_brands(
        q=params.get("q", "")[:200], sort=params.get("sort", "created"), page=1, page_size=MAX_ROWS
    )
    header = [
        "name",
        "slug",
        "url",
        "platform",
        "owner_email",
        "created_at",
        "analyses_30d",
        "llm_spend_30d_usd",
        "latest_status",
        "latest_score",
        "latest_at",
        "integrations",
        "growth_agent",
    ]
    return header, (
        [
            b["name"],
            b["slug"],
            b["url"],
            b["platform"],
            b["owner_email"],
            b["created_at"],
            b["runs_30d"],
            b["spend_30d"],
            (b["latest_run"] or {}).get("status"),
            (b["latest_run"] or {}).get("score"),
            (b["latest_run"] or {}).get("created_at"),
            b["integrations"],
            ("kill switch on" if b["growth_program"]["kill_switch"] else b["growth_program"]["status"])
            if b["growth_program"]
            else "",
        ]
        for b in data["results"]
    )


def payments(params) -> tuple[list[str], Iterable[list]]:
    from apps.accounts.models import InvoiceRecord

    from ..selectors.money import PAID_STATUSES, fx_rates, to_gbp

    months = _window(params, "months", (6, 12, 24), 12)
    since = timezone.now() - timedelta(days=31 * months)
    rates = fx_rates()
    qs = InvoiceRecord.objects.filter(created_at__gte=since).order_by("-created_at")
    header = [
        "created_at",
        "email",
        "plan",
        "status",
        "amount",
        "currency",
        "amount_gbp",
        "counted_as_revenue",
    ]
    return header, (
        [
            i.created_at,
            i.email,
            i.plan,
            i.status,
            i.amount,
            (i.currency or "").upper(),
            to_gbp(i.amount, i.currency, rates),
            i.status in PAID_STATUSES,
        ]
        for i in qs.iterator()
    )


def costs(params) -> tuple[list[str], Iterable[list]]:
    from ..selectors.money import costs_and_margin

    days = _window(params, "days", (7, 30, 90), 30)
    accounts = costs_and_margin(days)["accounts"]
    header = list(accounts[0].keys()) if accounts else ["email", "revenue_gbp", "cost_gbp", "margin_gbp"]
    return header, ([a.get(k) for k in header] for a in accounts)


def blocks(params) -> tuple[list[str], Iterable[list]]:
    from apps.accounts.models import LimitBlockEvent

    days = _window(params, "days", (7, 30, 90), 30)
    qs = LimitBlockEvent.objects.filter(created_at__gte=timezone.now() - timedelta(days=days))
    key = params.get("limit_key", "")
    if key in LimitBlockEvent.Limit.values:
        qs = qs.filter(limit_key=key)
    header = ["created_at", "email", "limit", "message"]
    return header, (
        [e.created_at, e.email, e.get_limit_key_display(), e.message]
        for e in qs.order_by("-created_at").iterator()
    )


def ai_usage(params) -> tuple[list[str], Iterable[list]]:
    from ..selectors import ai_usage as sel

    days = _window(params, "days", sel.WINDOWS, 30)
    flag = params.get("flag", "")
    rows = sel.filter_and_sort(
        sel.user_rows(days),
        q=params.get("q", "")[:200],
        plan=params.get("plan", "")[:40],
        flag=flag if flag in sel.USER_FLAGS else "",
        sort=params.get("sort", "spend"),
        descending=params.get("order", "desc") != "asc",
    )
    header = [
        "email",
        "plan",
        f"ai_spend_{days}d_usd",
        "calls",
        "failed_calls",
        "tokens",
        "analyses",
        "top_feature",
        "last_used_at",
        "budget_usd",
        "budget_spent_30d_usd",
        "budget_pct",
        "spike_last_24h_usd",
    ]
    return header, (
        [
            r["email"],
            r["plan_label"],
            r["spend_usd"],
            r["calls"],
            r["failed_calls"],
            r["tokens"],
            r["analyses"],
            r["top_feature_label"],
            r["last_used_at"],
            r["budget_usd"],
            r["budget_spent_30d_usd"],
            r["budget_pct"],
            (r["spike"] or {}).get("last_24h_usd"),
        ]
        for r in rows
    )


def backlinks(params) -> tuple[list[str], Iterable[list]]:
    from ..selectors import backlinks as sel

    qs = sel.domains_queryset(
        vendor=params.get("vendor", "")[:40],
        q=params.get("q", "").strip()[:200],
        link_type=params.get("link_type", "")[:20],
        country=params.get("country", "").strip()[:8],
        niche=params.get("niche", "").strip()[:40],
        follow=params.get("follow", "")[:10],
        rel=params.get("rel", "")[:12],
        domain_type=params.get("domain_type", "")[:30],
        sort=params.get("sort", "margin")[:20],
        descending=None if params.get("order") not in ("asc", "desc") else params.get("order") == "desc",
    )
    header = [
        "vendor",
        "domain",
        "link_type",
        "domain_type",
        "domain_authority",
        "domain_rank",
        "spam_score",
        "organic_traffic",
        "currency",
        "wholesale",
        "retail",
        "margin",
        "margin_pct",
        "lead_time_days",
        "paid_orders",
        "country",
        "niches",
        "cost_per_da",
        "referring_domains",
        "backlinks",
        "dataforseo_rank",
        "dataforseo_checked_at",
        "ai_citations",
        "last_seen_at",
    ]
    return header, (
        [
            r["vendor"],
            r["domain"],
            r["link_rel_label"],
            r["domain_type_label"] or "",
            r["domain_authority"],
            r["domain_rank"],
            r["spam_score"],
            r["monthly_traffic"],
            r["currency"],
            r["wholesale"],
            r["retail"],
            r["margin"],
            r["margin_pct"],
            r["lead_time_days"],
            r["orders"],
            r["country"],
            "; ".join(r["niche_tags"]),
            r["cost_per_da"],
            *(
                (
                    r["strength"]["referring_domains"],
                    r["strength"]["backlinks"],
                    r["strength"]["rank"],
                    r["strength"]["fetched_at"],
                )
                if r["strength"]
                else ("", "", "", "")
            ),
            r["ai_citations"],
            r["last_seen_at"],
        ]
        for r in (sel.domain_row(d) for d in qs.iterator(chunk_size=500))
    )


def _window(params, key: str, allowed: tuple[int, ...], default: int) -> int:
    try:
        value = int(params.get(key, default))
    except (TypeError, ValueError):
        return default
    return value if value in allowed else default


def _leads(kind: str, params) -> tuple[list[str], Iterable[list]]:
    from ..selectors import leads as leads_selector

    row = leads_selector.ROW[kind]
    header = list(leads_selector.COLUMNS[kind])
    rows = (row(lead) for lead in leads_selector.filtered(kind, params)[:MAX_ROWS])
    return header, ([r[h] for h in header] for r in rows)


def growth_leads(params) -> tuple[list[str], Iterable[list]]:
    return _leads("growth", params)


def enterprise_leads(params) -> tuple[list[str], Iterable[list]]:
    return _leads("enterprise", params)


DATASETS: dict[str, Callable] = {
    "growth-leads": growth_leads,
    "enterprise-leads": enterprise_leads,
    "users": users,
    "brands": brands,
    "payments": payments,
    "costs": costs,
    "blocks": blocks,
    "ai-usage": ai_usage,
    "backlinks": backlinks,
}
