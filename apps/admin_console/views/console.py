from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response

from shared.exceptions import NotFoundError, ValidationError

from ..models import AdminAuditLog
from ..selectors import brands as brands_selector
from ..selectors import overview as overview_selector
from ..selectors import usage as usage_selector
from ..selectors import user_detail as detail_selector
from ..selectors import users as users_selector
from ..serializers import OverrideRequestSerializer, UserRowSerializer
from ..services import audit
from ..services import overrides as overrides_service
from ..services.delete_user import unfinished_deletions
from .base import ConsoleAPIView, parse_email, parse_page


def _actor(request) -> str:
    return request.user.email or request.user.get_username()


class OverviewView(ConsoleAPIView):
    """GET /api/admin/overview/"""

    def get(self, request):
        data = overview_selector.overview()
        data["directory_connected"] = users_selector.directory_available()
        return Response(data)


class UserListView(ConsoleAPIView):
    """GET /api/admin/users/?q=&plan=&status=&account_type=&flag=&sort=&order=&page=&page_size="""

    def get(self, request):
        p = request.query_params
        page, size = parse_page(p)
        rows = users_selector.filter_and_sort(
            users_selector.build_roster(),
            q=p.get("q", "")[:200],
            plan=p.get("plan", ""),
            status=p.get("status", ""),
            account_type=p.get("account_type", ""),
            flag=p.get("flag", ""),
            sort=p.get("sort", "signed_up"),
            descending=p.get("order", "desc") != "asc",
        )
        start = (page - 1) * size
        shown = rows[start : start + size]
        deletions = unfinished_deletions([r.email for r in shown])
        return Response(
            {
                "count": len(rows),
                "page": page,
                "page_size": size,
                "directory_connected": users_selector.directory_available(),
                "results": UserRowSerializer(shown, many=True, context={"deletions": deletions}).data,
            }
        )


class UserDetailView(ConsoleAPIView):
    """GET /api/admin/users/<email>/ — audit-logged."""

    def get(self, request, email: str):
        email = parse_email(email)
        if not detail_selector.account_exists(email):
            raise NotFoundError("No account with that email.")
        audit.record(
            actor_email=_actor(request), action=AdminAuditLog.Action.VIEW_USER, target=email, request=request
        )
        return Response(detail_selector.user_detail(email))


class UserPhoneView(ConsoleAPIView):
    """POST /api/admin/users/<email>/phone/ — the full phone number, audit-logged on every reveal."""

    def post(self, request, email: str):
        email = parse_email(email)
        if not detail_selector.account_exists(email):
            raise NotFoundError("No account with that email.")
        audit.record(
            actor_email=_actor(request),
            action=AdminAuditLog.Action.PHONE_REVEALED,
            target=email,
            request=request,
        )
        return Response({"phone_number": detail_selector.phone_for(email)})


class UserUsageView(ConsoleAPIView):
    """GET /api/admin/users/<email>/usage/ — credits: used / allowed / remaining."""

    def get(self, request, email: str):
        email = parse_email(email)
        if not detail_selector.account_exists(email):
            raise NotFoundError("No account with that email.")
        return Response(usage_selector.account_usage(email))


class UserCreditHistoryView(ConsoleAPIView):
    """GET /api/admin/users/<email>/credit-history/?page=&page_size="""

    def get(self, request, email: str):
        email = parse_email(email)
        if not detail_selector.account_exists(email):
            raise NotFoundError("No account with that email.")
        page, size = parse_page(request.query_params, default_size=20)
        if page > 50:
            raise ValidationError("History is limited to the first 50 pages.")
        return Response(usage_selector.credit_history(email, page, size))


class UserOverrideListView(ConsoleAPIView):
    """POST /api/admin/users/<email>/overrides/ — set (create or replace) one limit."""

    def post(self, request, email: str):
        email = parse_email(email)
        body = OverrideRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        overrides_service.set_override(
            email=email,
            limit_key=data["limit_key"],
            value=data["value"],
            reason=data["reason"],
            expires_at=data.get("expires_at"),
            actor_email=_actor(request),
            request=request,
        )
        return Response(usage_selector.account_usage(email), status=status.HTTP_200_OK)


class UserOverrideDetailView(ConsoleAPIView):
    """DELETE /api/admin/users/<email>/overrides/<limit_key>/"""

    def delete(self, request, email: str, limit_key: str):
        email = parse_email(email)
        overrides_service.remove_override(
            email=email, limit_key=limit_key, actor_email=_actor(request), request=request
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class BrandListView(ConsoleAPIView):
    """GET /api/admin/brands/?q=&sort=&page=&page_size="""

    def get(self, request):
        p = request.query_params
        page, size = parse_page(p)
        return Response(
            brands_selector.list_brands(
                q=p.get("q", "")[:200], sort=p.get("sort", "created"), page=page, page_size=size
            )
        )


class AuditLogView(ConsoleAPIView):
    """GET /api/admin/audit-log/?target=&action=&page= — read-only."""

    def get(self, request):
        p = request.query_params
        page, size = parse_page(p, default_size=50)
        qs = AdminAuditLog.objects.all()
        if p.get("target"):
            qs = qs.filter(target__iexact=p["target"].strip()[:255])
        if p.get("action") in AdminAuditLog.Action.values:
            qs = qs.filter(action=p["action"])
        total = qs.count()
        start = (page - 1) * size
        rows = [
            {
                "created_at": r.created_at,
                "actor_email": r.actor_email,
                "action": r.action,
                "action_label": r.get_action_display(),
                "target": r.target,
                "detail": r.detail,
                "ip_address": r.ip_address,
            }
            for r in qs[start : start + size]
        ]
        return Response({"count": total, "page": page, "page_size": size, "results": rows})
