"""Delete a customer account for good. The delete runs in the background.

POST /api/admin/users/<email>/delete/ {confirm, reason}: check and start it
GET  /api/admin/users/<email>/deletion/: how it is going"""

from __future__ import annotations

from rest_framework import serializers
from rest_framework.response import Response

from shared.exceptions import ForbiddenError

from ..services.audit import client_ip
from ..services.delete_user import deletion_state, start_deletion
from ..services.team import is_admin
from ..throttling import AdminConsoleActionThrottle
from .base import ConsoleAPIView, parse_email


class DeleteRequest(serializers.Serializer):
    confirm = serializers.CharField(max_length=254, trim_whitespace=True)
    reason = serializers.CharField(max_length=500, trim_whitespace=True)


class UserDeleteView(ConsoleAPIView):
    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]

    def post(self, request, email: str):
        email = parse_email(email)
        body = DeleteRequest(data=request.data)
        body.is_valid(raise_exception=True)
        state = start_deletion(request.user, email, ip=client_ip(request), **body.validated_data)
        return Response(state, status=202)


class UserDeletionStateView(ConsoleAPIView):
    """Polled by the page while a delete runs, so only the general rate limit applies."""

    def get(self, request, email: str):
        if not is_admin(request.user):
            raise ForbiddenError("Only admins can delete accounts.")
        return Response(deletion_state(parse_email(email)))
