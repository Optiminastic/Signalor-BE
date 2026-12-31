"""Customers' backlink requests: GET /api/admin/backlink-requests/ and POST .../<id>/status/."""

from __future__ import annotations

from rest_framework.response import Response

from apps.analyzer.models import BacklinkRequest
from shared.exceptions import NotFoundError, ValidationError

from ..selectors import backlink_requests as selector
from ..services import audit
from ..throttling import AdminConsoleActionThrottle
from .base import ConsoleAPIView, parse_page


class BacklinkRequestListView(ConsoleAPIView):
    """GET /api/admin/backlink-requests/?status=&q=&page="""

    def get(self, request):
        page, size = parse_page(request.query_params)
        return Response(selector.list_requests(request.query_params, page=page, page_size=size))


class BacklinkRequestStatusView(ConsoleAPIView):
    """POST /api/admin/backlink-requests/<id>/status/ {status}. Audited."""

    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]

    def post(self, request, pk: int):
        status = str(request.data.get("status", ""))[:20]
        if status not in BacklinkRequest.Status.values:
            raise ValidationError(f"status must be one of {', '.join(BacklinkRequest.Status.values)}.")
        item = BacklinkRequest.objects.select_related("organization").filter(pk=pk).first()
        if item is None:
            raise NotFoundError("No such request.")
        previous = item.status
        if previous != status:
            item.status = status
            item.save(update_fields=["status", "updated_at"])
            audit.record(
                actor_email=request.user.email or request.user.get_username(),
                action="backlink_request_status_changed",
                target=f"backlink-request:{pk}",
                detail={"domain": item.domain, "from": previous, "to": status},
                request=request,
            )
        return Response({"id": item.id, "status": item.status})
