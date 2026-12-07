"""Shared base for every console endpoint: one place for auth, permission and
rate limit, so no console view can ship without them."""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from rest_framework.views import APIView

from shared.exceptions import ValidationError

from ..authentication import AdminTokenAuthentication, IsConsoleStaff
from ..throttling import AdminConsoleThrottle

MAX_PAGE_SIZE = 100


class ConsoleAPIView(APIView):
    authentication_classes = [AdminTokenAuthentication]
    permission_classes = [IsConsoleStaff]
    throttle_classes = [AdminConsoleThrottle]


def parse_email(raw: str) -> str:
    email = (raw or "").strip().lower()
    try:
        validate_email(email)
    except DjangoValidationError as exc:
        raise ValidationError("Invalid email.") from exc
    return email


def parse_page(params, default_size: int = 25) -> tuple[int, int]:
    try:
        page = max(1, int(params.get("page", 1)))
        size = min(MAX_PAGE_SIZE, max(1, int(params.get("page_size", default_size))))
    except (TypeError, ValueError) as exc:
        raise ValidationError("page and page_size must be integers.") from exc
    return page, size
