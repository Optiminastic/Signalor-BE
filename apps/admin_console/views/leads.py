"""Lead-gen form submissions: GET /api/admin/leads/ and POST .../<kind>/<id>/status/."""

from __future__ import annotations

from rest_framework.response import Response

from shared.exceptions import NotFoundError

from ..selectors import leads as leads_selector
from ..services import audit
from ..services import leads as leads_service
from ..throttling import AdminConsoleActionThrottle
from .base import ConsoleAPIView, parse_page


def _actor(request) -> str:
    return request.user.email or request.user.get_username()


def _kind(raw: str) -> str:
    if raw not in leads_selector.KINDS:
        raise NotFoundError("Unknown lead form.")
    return raw


class LeadListView(ConsoleAPIView):
    """GET /api/admin/leads/?kind=growth|enterprise&status=&service=&days=7|30|90&q=&page="""

    def get(self, request):
        p = request.query_params
        page, size = parse_page(p)
        return Response(
            leads_selector.list_leads(_kind(p.get("kind", "growth")), p, page=page, page_size=size)
        )


class LeadStatusView(ConsoleAPIView):
    """POST /api/admin/leads/<kind>/<id>/status/ {status}. Audited."""

    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]

    def post(self, request, kind: str, lead_id: int):
        status = str(request.data.get("status", ""))[:20]
        lead, previous = leads_service.set_status(_kind(kind), lead_id, status)
        if previous != status:
            audit.record(
                actor_email=_actor(request),
                action="lead_status_changed",
                target=f"{kind}-lead:{lead_id}",
                detail={"from": previous, "to": status},
                request=request,
            )
        return Response(lead)
