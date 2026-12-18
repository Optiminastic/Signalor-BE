from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from shared.exceptions import AppError

from ..models import AdminAuditLog
from ..serializers import GoogleLoginRequestSerializer, LoginRequestSerializer
from ..services import audit, google_login
from ..services.tokens import authenticate_staff, issue_token, token_ttl_seconds
from ..throttling import AdminLoginThrottle
from .base import ConsoleAPIView


class LoginView(APIView):
    """POST /api/admin/auth/login/ — staff credentials → console token."""

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [AdminLoginThrottle]

    def post(self, request):
        body = LoginRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        identifier = body.validated_data["identifier"]
        user = authenticate_staff(identifier, body.validated_data["password"])
        if user is None:
            audit.record(
                actor_email=identifier if "@" in identifier else "",
                action=AdminAuditLog.Action.LOGIN_FAILED,
                target=identifier,
                request=request,
            )
            raise AppError(
                "Invalid credentials.", code="invalid_credentials", status_code=status.HTTP_401_UNAUTHORIZED
            )
        audit.record(
            actor_email=user.email,
            action=AdminAuditLog.Action.LOGIN,
            target=user.get_username(),
            request=request,
        )
        return Response(
            {
                "token": issue_token(user),
                "expires_in": token_ttl_seconds(),
                "user": {"username": user.get_username(), "email": user.email},
            }
        )


class GoogleLoginView(APIView):
    """POST /api/admin/auth/google/ — a Google sign-in token → console token.

    Google proves the email; the staff row decides access, exactly as for a password.
    """

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [AdminLoginThrottle]

    def post(self, request):
        body = GoogleLoginRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            email = google_login.verified_email(body.validated_data["credential"])
        except google_login.GoogleLoginUnavailable as exc:
            raise AppError(
                str(exc), code="google_unavailable", status_code=status.HTTP_503_SERVICE_UNAVAILABLE
            ) from exc
        user = google_login.staff_for_email(email) if email else None
        if user is None:
            audit.record(
                actor_email=email or "",
                action=AdminAuditLog.Action.LOGIN_FAILED,
                target=email or "google",
                detail={"method": "google"},
                request=request,
            )
            raise AppError(
                "That Google account does not have console access.",
                code="not_staff",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        audit.record(
            actor_email=user.email,
            action=AdminAuditLog.Action.LOGIN,
            target=user.get_username(),
            detail={"method": "google"},
            request=request,
        )
        return Response(
            {
                "token": issue_token(user),
                "expires_in": token_ttl_seconds(),
                "user": {"username": user.get_username(), "email": user.email},
            }
        )


class MeView(ConsoleAPIView):
    """GET /api/admin/auth/me/ — who the token belongs to."""

    def get(self, request):
        from django.db.models import Count

        from ..models import AdminAlert
        from ..selectors.leads import new_counts

        open_alerts = dict(
            AdminAlert.objects.filter(resolved_at__isnull=True)
            .values_list("severity")
            .annotate(n=Count("id"))
        )
        return Response(
            {
                "username": request.user.get_username(),
                "email": request.user.email,
                "open_alerts": open_alerts,
                "new_leads": sum(new_counts().values()),
            }
        )
