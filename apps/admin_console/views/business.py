"""Phase 2 endpoints: costs & margins, revenue, funnel, daily metrics. Read-only."""

from __future__ import annotations

from rest_framework.response import Response

from shared.exceptions import ValidationError

from ..selectors import funnel as funnel_selector
from ..selectors import metrics as metrics_selector
from ..selectors import money as money_selector
from .base import ConsoleAPIView


def parse_window(params, key: str, allowed: tuple[int, ...], default: int) -> int:
    raw = params.get(key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{key} must be one of {', '.join(map(str, allowed))}.") from exc
    if value not in allowed:
        raise ValidationError(f"{key} must be one of {', '.join(map(str, allowed))}.")
    return value


class CostsView(ConsoleAPIView):
    """GET /api/admin/costs/?days=7|30|90"""

    def get(self, request):
        days = parse_window(request.query_params, "days", (7, 30, 90), 30)
        return Response(money_selector.costs_and_margin(days))


class RevenueView(ConsoleAPIView):
    """GET /api/admin/revenue/?months=6|12|24"""

    def get(self, request):
        months = parse_window(request.query_params, "months", (6, 12, 24), 12)
        return Response(money_selector.revenue(months))


class FunnelView(ConsoleAPIView):
    """GET /api/admin/funnel/?days=7|30|90"""

    def get(self, request):
        days = parse_window(request.query_params, "days", (7, 30, 90), 30)
        return Response(funnel_selector.funnel(days))


class DailyMetricsView(ConsoleAPIView):
    """GET /api/admin/metrics/daily/?days=30|90|365"""

    def get(self, request):
        days = parse_window(request.query_params, "days", (30, 90, 365), 90)
        return Response(metrics_selector.recent(days))


class HealthView(ConsoleAPIView):
    """GET /api/admin/health/"""

    def get(self, request):
        from ..selectors import health

        return Response(health.system_health())


class ProviderBalancesView(ConsoleAPIView):
    """GET /api/admin/providers/?refresh=1 (cached for 10 minutes otherwise)"""

    def get(self, request):
        from ..services import providers

        return Response(providers.balances(refresh=request.query_params.get("refresh") == "1"))


class GrowthView(ConsoleAPIView):
    """GET /api/admin/growth/"""

    def get(self, request):
        from ..selectors import growth

        return Response(growth.growth_overview())


class ReferralsView(ConsoleAPIView):
    """GET /api/admin/referrals/"""

    def get(self, request):
        from ..selectors import referrals

        return Response(
            {"referrals": referrals.referrals_summary(), "partners": referrals.partners_summary()}
        )


class AIUsageView(ConsoleAPIView):
    """GET /api/admin/ai-usage/?days=7|30|90&q=&plan=&flag=&sort=&order=&page=&page_size="""

    def get(self, request):
        from ..selectors import ai_usage
        from .base import parse_page

        p = request.query_params
        days = parse_window(p, "days", ai_usage.WINDOWS, 30)
        page, size = parse_page(p)
        flag = p.get("flag", "")
        rows = ai_usage.filter_and_sort(
            ai_usage.user_rows(days),
            q=p.get("q", "")[:200],
            plan=p.get("plan", "")[:40],
            flag=flag if flag in ai_usage.USER_FLAGS else "",
            sort=p.get("sort", "spend"),
            descending=p.get("order", "desc") != "asc",
        )
        start = (page - 1) * size
        return Response(
            {
                **ai_usage.overview(days),
                "count": len(rows),
                "page": page,
                "page_size": size,
                "results": rows[start : start + size],
            }
        )


class AIUsageAccountView(ConsoleAPIView):
    """GET /api/admin/ai-usage/<email>/?days=7|30|90 : audit-logged (a sensitive read)."""

    def get(self, request, email: str):
        from ..models import AdminAuditLog
        from ..selectors import ai_usage
        from ..services import audit
        from .base import parse_email
        from .console import _actor

        email = parse_email(email)
        days = parse_window(request.query_params, "days", ai_usage.WINDOWS, 30)
        audit.record(
            actor_email=_actor(request),
            action=AdminAuditLog.Action.VIEW_USER,
            target=email,
            detail={"page": "ai_usage", "days": days},
            request=request,
        )
        return Response(ai_usage.account(email, days))


class BacklinksView(ConsoleAPIView):
    """GET /api/admin/backlinks/?days=30|90|365 : vendors, totals, stuck and recent orders."""

    def get(self, request):
        from ..selectors import backlinks

        days = parse_window(request.query_params, "days", backlinks.WINDOWS, 90)
        return Response(backlinks.overview(days))


class BacklinkDomainsView(ConsoleAPIView):
    """GET /api/admin/backlinks/domains/?vendor=&q=&link_type=&sort=&order=&page=&page_size="""

    def get(self, request):
        from ..selectors import backlinks
        from .base import parse_page

        p = request.query_params
        page, size = parse_page(p)
        qs = backlinks.domains_queryset(
            vendor=p.get("vendor", "")[:40],
            q=p.get("q", "").strip()[:200],
            link_type=p.get("link_type", "")[:20],
            sort=p.get("sort", "margin"),
            descending=p.get("order", "desc") != "asc",
        )
        count = qs.count()
        start = (page - 1) * size
        return Response(
            {
                "count": count,
                "page": page,
                "page_size": size,
                "results": [backlinks.domain_row(d) for d in qs[start : start + size]],
                "vendors": backlinks.vendor_options(),
                "link_types": backlinks.link_type_options(),
            }
        )
