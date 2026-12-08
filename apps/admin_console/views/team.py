"""Team & access: list staff, invite people, cancel invites, remove access.

Writes are admin-only (checked in ``services.team``), rate-limited as actions
and audit-logged. The two invite endpoints are public (the visitor has no
account yet), rate-limited per IP like sign-in, and reveal only the invited
email and role for a valid, unused link.
"""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from ..models import AdminAuditLog
from ..services import audit, team
from ..services.tokens import issue_token, token_ttl_seconds
from ..throttling import AdminConsoleActionThrottle, AdminLoginThrottle
from .base import ConsoleAPIView
from .console import _actor


class InviteRequest(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    role = serializers.ChoiceField(choices=["staff", "admin"], default="staff")


class AcceptRequest(serializers.Serializer):
    token = serializers.CharField(max_length=200)
    username = serializers.CharField(max_length=150, trim_whitespace=True, required=False, allow_blank=True, default="")
    name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    password = serializers.CharField(max_length=256, trim_whitespace=False)


class ReasonRequest(serializers.Serializer):
    reason = serializers.CharField(max_length=500, trim_whitespace=True)


class _Write(ConsoleAPIView):
    throttle_classes = [*ConsoleAPIView.throttle_classes, AdminConsoleActionThrottle]


class TeamView(ConsoleAPIView):
    """GET /api/admin/team/ : members, open invites, and whether the caller can manage them."""

    def get(self, request):
        data = team.overview()
        data["can_manage"] = team.is_admin(request.user)
        data["me"] = request.user.pk
        return Response(data)


class InviteCreateView(_Write):
    """POST /api/admin/team/invites/ {email, role} : returns the link once."""

    def post(self, request):
        body = InviteRequest(data=request.data)
        body.is_valid(raise_exception=True)
        created = team.create_invite(request.user, body.validated_data["email"], body.validated_data["role"])
        audit.record(
            actor_email=_actor(request),
            action=AdminAuditLog.Action.STAFF_INVITED,
            target=created.invite.email,
            detail={"role": created.invite.role, "invite_id": created.invite.pk, "emailed": created.emailed},
            request=request,
        )
        return Response(
            {
                "id": created.invite.pk,
                "email": created.invite.email,
                "role": created.invite.role,
                "expires_at": created.invite.expires_at,
                "emailed": created.emailed,
                # Shown once, to the admin who made it: it is the only copy.
                "link": created.link,
            },
            status=status.HTTP_201_CREATED,
        )


class InviteRevokeView(_Write):
    """POST /api/admin/team/invites/<id>/revoke/ {reason}"""

    def post(self, request, invite_id: int):
        body = ReasonRequest(data=request.data)
        body.is_valid(raise_exception=True)
        invite = team.revoke_invite(request.user, invite_id)
        audit.record(
            actor_email=_actor(request),
            action=AdminAuditLog.Action.INVITE_REVOKED,
            target=invite.email,
            detail={"invite_id": invite.pk, "reason": body.validated_data["reason"]},
            request=request,
        )
        return Response({"ok": True})


class MemberRemoveView(_Write):
    """POST /api/admin/team/members/<id>/remove/ {reason}"""

    def post(self, request, user_id: int):
        body = ReasonRequest(data=request.data)
        body.is_valid(raise_exception=True)
        user = team.remove_access(request.user, user_id)
        audit.record(
            actor_email=_actor(request),
            action=AdminAuditLog.Action.ACCESS_REMOVED,
            target=user.email or user.get_username(),
            detail={"user_id": user.pk, "reason": body.validated_data["reason"]},
            request=request,
        )
        return Response({"ok": True})


class _Public(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [AdminLoginThrottle]


class InviteLookupView(_Public):
    """GET /api/admin/auth/invite/<token>/ : who the invite is for."""

    def get(self, request, token: str):
        invite = team.open_invite(token)
        returning = team.returning_account(invite)
        return Response(
            {
                "email": invite.email,
                "role": invite.role,
                "expires_at": invite.expires_at,
                # A removed member coming back keeps their username.
                "returning_username": returning.get_username() if returning else None,
            }
        )


class InviteAcceptView(_Public):
    """POST /api/admin/auth/invite/accept/ {token, username, name, password} -> console token"""

    def post(self, request):
        body = AcceptRequest(data=request.data)
        body.is_valid(raise_exception=True)
        v = body.validated_data
        user, invite = team.accept_invite(v["token"], username=v["username"], password=v["password"], name=v["name"])
        audit.record(
            actor_email=user.email,
            action=AdminAuditLog.Action.INVITE_ACCEPTED,
            target=user.get_username(),
            detail={"invite_id": invite.pk, "role": invite.role, "invited_by": invite.invited_by},
            request=request,
        )
        return Response(
            {
                "token": issue_token(user),
                "expires_in": token_ttl_seconds(),
                "user": {"username": user.get_username(), "email": user.email},
            },
            status=status.HTTP_201_CREATED,
        )
