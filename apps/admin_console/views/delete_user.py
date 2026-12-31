"""POST /api/admin/users/<email>/delete/ {confirm, reason}: delete a customer account for good."""

from __future__ import annotations

from rest_framework import serializers
from rest_framework.response import Response

from ..models import AdminAuditLog
from ..services import audit
from ..services.delete_user import delete_customer
from ..throttling import AdminConsoleActionThrottle
from .base import ConsoleAPIView, parse_email
from .console import _actor


class DeleteRequest(serializers.Serializer):
    confirm = serializers.CharField(max_length=254, trim_whitespace=True)
    reason = serializers.CharField(max_length=500, trim_whitespace=True)


class UserDeleteView(ConsoleAPIView):
    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]

    def post(self, request, email: str):
        email = parse_email(email)
        body = DeleteRequest(data=request.data)
        body.is_valid(raise_exception=True)
        counts = delete_customer(request.user, email, body.validated_data["confirm"])
        audit.record(
            actor_email=_actor(request),
            action=AdminAuditLog.Action.ACCOUNT_DELETED,
            target=email,
            detail={
                "reason": body.validated_data["reason"],
                "deleted": {k: v for k, v in counts.items() if v},
            },
            request=request,
        )
        return Response({"ok": True, "staff_account_kept": bool(counts.get("staff_account_kept"))})
