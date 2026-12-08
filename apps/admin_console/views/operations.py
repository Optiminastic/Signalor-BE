"""Phase 4 endpoints: alerts, the blocked-action log and the two safe actions."""

from __future__ import annotations

from django.db.models import Count
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.response import Response

from shared.exceptions import NotFoundError, ValidationError

from ..models import AdminAlert
from ..selectors import blocks as blocks_selector
from ..services import actions, alerts, audit, exports, notes
from ..throttling import AdminConsoleActionThrottle, AdminConsoleExportThrottle
from .base import ConsoleAPIView, parse_email, parse_page
from .business import parse_window


def _actor(request) -> str:
    return request.user.email or request.user.get_username()


def _alert(a: AdminAlert) -> dict:
    return {
        "id": a.id,
        "key": a.key,
        "kind": a.kind,
        "severity": a.severity,
        "title": a.title,
        "detail": a.detail,
        "link": a.link,
        "first_seen_at": a.first_seen_at,
        "last_seen_at": a.last_seen_at,
        "resolved_at": a.resolved_at,
        "acknowledged_by": a.acknowledged_by,
        "acknowledged_at": a.acknowledged_at,
    }


SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


class AlertListView(ConsoleAPIView):
    """GET /api/admin/alerts/?state=open|resolved"""

    def get(self, request):
        state = request.query_params.get("state", "open")
        if state not in ("open", "resolved"):
            raise ValidationError("state must be open or resolved.")
        qs = AdminAlert.objects.filter(resolved_at__isnull=(state == "open"))
        if state == "open":
            rows = sorted(
                qs,
                key=lambda a: (
                    SEVERITY_ORDER.get(a.severity, 9),
                    a.acknowledged_at is not None,
                    -a.first_seen_at.timestamp(),
                ),
            )
        else:
            rows = list(qs.order_by("-resolved_at")[:100])
        counts = dict(
            AdminAlert.objects.filter(resolved_at__isnull=True)
            .values_list("severity")
            .annotate(n=Count("id"))
        )
        last = AdminAlert.objects.order_by("-last_seen_at").values_list("last_seen_at", flat=True).first()
        return Response(
            {
                "state": state,
                "open_counts": counts,
                "last_checked_at": last,
                "results": [_alert(a) for a in rows],
            }
        )


class AlertCheckView(ConsoleAPIView):
    """POST /api/admin/alerts/check/ : run every rule now."""

    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]

    def post(self, request):
        result = alerts.evaluate()
        audit.record(actor_email=_actor(request), action="alerts_checked", detail=result, request=request)
        return Response(result)


class AlertAcknowledgeView(ConsoleAPIView):
    """POST /api/admin/alerts/<id>/acknowledge/"""

    def post(self, request, alert_id: int):
        alert = alerts.acknowledge(alert_id, _actor(request))
        if alert is None:
            raise NotFoundError("No such alert.")
        audit.record(
            actor_email=_actor(request),
            action="alert_acknowledged",
            target=alert.key,
            detail={"title": alert.title},
            request=request,
        )
        return Response(_alert(alert))


class BlockListView(ConsoleAPIView):
    """GET /api/admin/blocks/?days=7|30|90&limit_key=&q=&page="""

    def get(self, request):
        p = request.query_params
        days = parse_window(p, "days", (7, 30, 90), 30)
        page, size = parse_page(p, default_size=50)
        key = p.get("limit_key", "")
        from apps.accounts.models import LimitBlockEvent

        if key and key not in LimitBlockEvent.Limit.values:
            raise ValidationError("Unknown limit.")
        return Response(blocks_selector.blocks(days, key, (p.get("q") or "")[:100], page, size))


class StopRunView(ConsoleAPIView):
    """POST /api/admin/runs/<slug>/stop/ {reason}"""

    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]

    def post(self, request, slug: str):
        return Response(
            actions.stop_stuck_run(
                slug, reason=request.data.get("reason", ""), actor_email=_actor(request), request=request
            )
        )


class KillSwitchView(ConsoleAPIView):
    """POST /api/admin/growth/<slug>/kill-switch/ {reason} : turn it on. Turning it off is not offered."""

    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]

    def post(self, request, slug: str):
        return Response(
            actions.engage_kill_switch(
                slug, reason=request.data.get("reason", ""), actor_email=_actor(request), request=request
            )
        )


class ExportView(ConsoleAPIView):
    """GET /api/admin/export/<dataset>/ : CSV with the page's filters. Audited, rate-limited."""

    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleExportThrottle]

    def get(self, request, dataset: str):
        builder = exports.DATASETS.get(dataset)
        if builder is None:
            raise NotFoundError("Unknown export.")
        header, rows = builder(request.query_params)
        body, count = exports.to_csv(header, rows)
        filters = {k: v[:100] for k, v in request.query_params.items() if k not in ("page", "page_size")}
        audit.record(
            actor_email=_actor(request),
            action="exported",
            target=dataset,
            detail={"rows": count, "filters": filters},
            request=request,
        )
        stamp = timezone.now().strftime("%Y-%m-%d")
        response = HttpResponse(body, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="signalor-{dataset}-{stamp}.csv"'
        response["Cache-Control"] = "no-store"
        return response


class UserNotesView(ConsoleAPIView):
    """GET/POST /api/admin/users/<email>/notes/ {body, replaces?}"""

    def get(self, request, email: str):
        return Response({"results": notes.current_notes(parse_email(email))})

    def post(self, request, email: str):
        email = parse_email(email)
        replaces = request.data.get("replaces")
        if replaces not in (None, ""):
            try:
                replaces = int(replaces)
            except (TypeError, ValueError) as exc:
                raise ValidationError("replaces must be a note id.") from exc
        else:
            replaces = None
        notes.add_note(
            email,
            str(request.data.get("body", "")),
            actor_email=_actor(request),
            replaces_id=replaces,
            request=request,
        )
        return Response({"results": notes.current_notes(email)}, status=201)


class DripView(ConsoleAPIView):
    """GET /api/admin/drip/?days=7|30|90"""

    def get(self, request):
        from ..selectors.drip import drip_overview

        return Response(drip_overview(parse_window(request.query_params, "days", (7, 30, 90), 30)))


class RetryRunView(ConsoleAPIView):
    """POST /api/admin/runs/<slug>/retry/ {reason}"""

    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]

    def post(self, request, slug: str):
        return Response(
            actions.retry_stuck_run(
                slug, reason=request.data.get("reason", ""), actor_email=_actor(request), request=request
            )
        )


class KillSwitchReleaseView(ConsoleAPIView):
    """POST /api/admin/growth/<slug>/kill-switch/release/ {reason}"""

    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]

    def post(self, request, slug: str):
        return Response(
            actions.release_kill_switch(
                slug,
                reason=request.data.get("reason", ""),
                actor_email=_actor(request),
                actor_id=request.user.pk,
                request=request,
            )
        )


class PartnerPayoutView(ConsoleAPIView):
    """POST /api/admin/partners/<code>/payouts/ {currency, reference, reason}"""

    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]

    def post(self, request, code: str):
        d = request.data
        return Response(
            actions.record_partner_payout(
                code,
                str(d.get("currency", "")),
                reference=str(d.get("reference", "")),
                reason=str(d.get("reason", "")),
                actor_email=_actor(request),
                request=request,
            ),
            status=201,
        )
