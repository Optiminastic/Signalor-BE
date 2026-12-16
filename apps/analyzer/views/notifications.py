"""GET /api/analyzer/notifications/: the signed-in user's notification feed."""

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.auth.identity import resolve_request_email
from core.permissions.throttling import PollingThrottle

from ..services.notifications import feed


class NotificationsView(APIView):
    """Recent finished/failed analyses of the caller's brands and tasks assigned to them.

    Identity comes from the verified session (resolve_request_email); every item is
    scoped server-side to brands the caller may read, so the response never carries
    another account's activity.
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request) -> Response:
        email, err = resolve_request_email(request)
        if err:
            return err
        return Response({"items": feed(email)})
