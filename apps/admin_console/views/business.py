"""Phase 2 endpoints: costs & margins, revenue, funnel, daily metrics. Read-only."""

from __future__ import annotations

from rest_framework.response import Response

from shared.exceptions import ValidationError

from ..backlink_fields import DOMAIN_TYPES, LINK_RELS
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
    """GET /api/admin/backlinks/domains/?vendor=&q=&rel=&domain_type=&country=&niche=&sort=&order=&page=&page_size=

    Also accepts the older link_type= (placement) and follow= filters.
    """

    def get(self, request):
        from ..selectors import backlinks
        from ..services import backlink_metrics
        from .base import parse_page

        p = request.query_params
        page, size = parse_page(p)
        vendor = p.get("vendor", "")[:40]
        order = p.get("order", "")
        qs = backlinks.domains_queryset(
            vendor=vendor,
            q=p.get("q", "").strip()[:200],
            link_type=p.get("link_type", "")[:20],
            country=p.get("country", "").strip()[:8],
            niche=p.get("niche", "").strip()[:40],
            follow=p.get("follow", "")[:10],
            rel=p.get("rel", "")[:12],
            domain_type=p.get("domain_type", "")[:30],
            sort=p.get("sort", "margin")[:20],
            descending=None if order not in ("asc", "desc") else order == "desc",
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
                "link_rels": [{"value": k, "label": v} for k, v in LINK_RELS.items()],
                "domain_types": [{"value": k, "label": v} for k, v in DOMAIN_TYPES.items()],
                **backlinks.facet_options(vendor),
                "metrics": {
                    **backlink_metrics.coverage(vendor),
                    "configured": backlink_metrics.is_configured(),
                    "running": backlink_metrics.is_running(),
                    "last_run": backlink_metrics.last_run(),
                    "per_run": backlink_metrics.MAX_PER_RUN,
                },
            }
        )


class BacklinkMetricsRefreshView(ConsoleAPIView):
    """POST /api/admin/backlinks/metrics/refresh/ {vendor?}

    Starts a background DataForSEO lookup for catalog domains with no data or
    data older than 7 days. Paid calls, so it is action-throttled and audited.
    """

    def get_throttles(self):
        from ..throttling import AdminConsoleActionThrottle

        return [*super().get_throttles(), AdminConsoleActionThrottle()]

    def post(self, request):
        from rest_framework import status

        from apps.analyzer.models.backlinks import BacklinkProvider

        from ..services import audit, backlink_metrics

        vendor = str(request.data.get("vendor") or "")[:40]
        if vendor and not BacklinkProvider.objects.filter(slug=vendor).exists():
            raise ValidationError("Unknown vendor.")
        actor = request.user.email or request.user.get_username()
        try:
            started = backlink_metrics.start_refresh(vendor=vendor, actor=actor)
        except backlink_metrics.MetricsNotConfigured as exc:
            return Response({"detail": str(exc), "code": "not_configured"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except backlink_metrics.MetricsBusy as exc:
            return Response({"detail": str(exc), "code": "busy"}, status=status.HTTP_409_CONFLICT)
        audit.record(
            actor_email=actor,
            action="backlink_metrics_refreshed",
            target=vendor or "all vendors",
            detail=started,
            request=request,
        )
        return Response(started, status=status.HTTP_202_ACCEPTED)


class BacklinkVendorCreateView(ConsoleAPIView):
    """POST /api/admin/backlinks/vendors/ {display_name, homepage_url?, notes?, domains?: [...]}

    The vendor is created switched off (hidden from customers): see
    ``services.backlink_catalog`` for why.
    """

    def get_throttles(self):
        from ..throttling import AdminConsoleActionThrottle

        return [*super().get_throttles(), AdminConsoleActionThrottle()]

    def post(self, request):
        from rest_framework import status

        from ..serializers import BacklinkVendorRequestSerializer, first_error
        from ..services import backlink_catalog

        body = BacklinkVendorRequestSerializer(data=request.data)
        if not body.is_valid():
            raise ValidationError(first_error(body.errors))
        actor = request.user.email or request.user.get_username()
        result = backlink_catalog.create_vendor(body.validated_data, actor=actor, request=request)
        return Response(result, status=status.HTTP_201_CREATED)


class BacklinkDomainCreateView(ConsoleAPIView):
    """POST /api/admin/backlinks/vendors/<slug>/domains/ {domain, link_type, wholesale, retail, ...}"""

    def get_throttles(self):
        from ..throttling import AdminConsoleActionThrottle

        return [*super().get_throttles(), AdminConsoleActionThrottle()]

    def post(self, request, slug: str):
        from rest_framework import status

        from ..serializers import BacklinkDomainRequestSerializer, first_error
        from ..services import backlink_catalog

        body = BacklinkDomainRequestSerializer(data=request.data)
        if not body.is_valid():
            raise ValidationError(first_error(body.errors))
        actor = request.user.email or request.user.get_username()
        result = backlink_catalog.add_domain(slug[:40], body.validated_data, actor=actor, request=request)
        return Response(result, status=status.HTTP_201_CREATED)


class BacklinkDomainDetailView(ConsoleAPIView):
    """PUT /api/admin/backlinks/vendors/<slug>/domains/<id>/ {the full domain form}

    Replaces the domain's editable fields; same validation as adding one.
    """

    def get_throttles(self):
        from ..throttling import AdminConsoleActionThrottle

        return [*super().get_throttles(), AdminConsoleActionThrottle()]

    def put(self, request, slug: str, pk: int):
        from ..serializers import BacklinkDomainRequestSerializer, first_error
        from ..services import backlink_catalog

        body = BacklinkDomainRequestSerializer(data=request.data)
        if not body.is_valid():
            raise ValidationError(first_error(body.errors))
        actor = request.user.email or request.user.get_username()
        return Response(backlink_catalog.update_domain(slug[:40], pk, body.validated_data, actor=actor, request=request))


class BacklinkImportPreviewView(ConsoleAPIView):
    """POST /api/admin/backlinks/domains/import-preview/ (multipart: file, currency?, lead_time_days?)

    Reads a vendor price list and returns the validated rows and row errors.
    Writes nothing: the admin checks the preview, then saves with the vendor
    form or the bulk endpoint.
    """

    def get_parsers(self):
        from rest_framework.parsers import MultiPartParser

        return [MultiPartParser()]

    def get_throttles(self):
        from ..throttling import AdminConsoleActionThrottle

        return [*super().get_throttles(), AdminConsoleActionThrottle()]

    def post(self, request):
        from ..serializers import BacklinkImportRequestSerializer, first_error
        from ..services import backlink_import

        body = BacklinkImportRequestSerializer(data=request.data)
        if not body.is_valid():
            raise ValidationError(first_error(body.errors))
        v = body.validated_data
        upload = v["file"]
        if upload.size > backlink_import.MAX_FILE_BYTES:
            raise ValidationError("The file is over 1 MB. Split it into smaller files.")
        result = backlink_import.parse(
            upload.read(backlink_import.MAX_FILE_BYTES + 1),
            upload.name,
            currency=v["currency"],
            lead_time_days=v["lead_time_days"],
        )
        return Response(result)


class BacklinkDomainBulkView(ConsoleAPIView):
    """POST /api/admin/backlinks/vendors/<slug>/domains/bulk/ {domains: [...]} from a previewed import."""

    def get_throttles(self):
        from ..throttling import AdminConsoleActionThrottle

        return [*super().get_throttles(), AdminConsoleActionThrottle()]

    def post(self, request, slug: str):
        from rest_framework import status

        from ..serializers import BacklinkBulkDomainsRequestSerializer, first_error
        from ..services import backlink_catalog

        body = BacklinkBulkDomainsRequestSerializer(data=request.data)
        if not body.is_valid():
            raise ValidationError(first_error(body.errors))
        actor = request.user.email or request.user.get_username()
        result = backlink_catalog.add_domains(slug[:40], body.validated_data["domains"], actor=actor, request=request)
        return Response(result, status=status.HTTP_201_CREATED)
