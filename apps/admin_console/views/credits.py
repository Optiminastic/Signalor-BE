"""GET/POST /api/admin/users/<email>/credits/ — view and adjust an account's credits."""

from __future__ import annotations

from rest_framework import serializers
from rest_framework.response import Response

from apps.accounts import credits
from shared.exceptions import NotFoundError, ValidationError

from ..models import AdminAuditLog
from ..selectors import user_detail as detail_selector
from ..services import audit
from .base import ConsoleAPIView, parse_email
from .console import _actor


class CreditAdjustmentSerializer(serializers.Serializer):
    delta = serializers.IntegerField(
        min_value=-credits.MAX_STAFF_ADJUSTMENT, max_value=credits.MAX_STAFF_ADJUSTMENT
    )
    reason = serializers.CharField(max_length=500, trim_whitespace=True)

    def validate_delta(self, value):
        if value == 0:
            raise serializers.ValidationError("Enter a number of credits to add or remove.")
        return value


def _payload(email: str) -> dict:
    return {"email": email, "balance": credits.balance(email), "history": credits.history(email, limit=100)}


class UserCreditsView(ConsoleAPIView):
    def get(self, request, email: str):
        email = parse_email(email)
        if not detail_selector.account_exists(email):
            raise NotFoundError("No account with that email.")
        return Response(_payload(email))

    def post(self, request, email: str):
        email = parse_email(email)
        if not detail_selector.account_exists(email):
            raise NotFoundError("No account with that email.")
        body = CreditAdjustmentSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        delta, reason = body.validated_data["delta"], body.validated_data["reason"]
        try:
            entry = credits.adjust_by_staff(email, delta, reason=reason, actor=_actor(request))
        except credits.InsufficientCredits as exc:
            raise ValidationError(f"That would take the balance below zero (balance {exc.balance}).") from exc
        audit.record(
            actor_email=_actor(request),
            action=AdminAuditLog.Action.CREDITS_ADJUSTED,
            target=email,
            detail={"delta": delta, "balance_after": entry.balance_after, "reason": reason},
            request=request,
        )
        return Response(_payload(email))
