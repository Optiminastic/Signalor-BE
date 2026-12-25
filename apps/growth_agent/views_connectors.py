"""More apps for a brand, through the connector provider (Composio).

GET  programs/<slug>/connectors/                      -> whether it is set up, and each app's state
POST programs/<slug>/connectors/<app>/connect/        -> the provider's sign-in link for that app
POST programs/<slug>/connectors/<app>/disconnect/     -> remove this brand's connection to it

GET  programs/<slug>/app-writes/                      -> changes the agent proposed in connected apps
POST programs/<slug>/app-writes/<id>/approve/         -> the owner approves one: it is written once
POST programs/<slug>/app-writes/<id>/reject/          -> the owner rejects one: it never runs

Owner-only: the brand comes from the signed-in owner's program, and the provider
user id is derived from it on the server, so one brand can never see, use or remove
another brand's connection.
"""

from __future__ import annotations

from dataclasses import asdict

from rest_framework import serializers, status
from rest_framework.response import Response

from .models_apps import AppWrite
from .services.connectors import service, writes
from .services.connectors.provider import ConnectorError, configured
from .views import GrowthBaseView
from .views_control import _program_or_404


def _refused(exc: ConnectorError) -> Response:
    return Response({"detail": str(exc), "code": "connector_error"}, status=status.HTTP_409_CONFLICT)


class ConnectorListView(GrowthBaseView):
    def get(self, request, org_slug: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        if configured() is None:
            return Response({"available": False, "apps": []})
        try:
            apps = service.cards(program.organization)
        except ConnectorError as exc:
            return _refused(exc)
        return Response({"available": True, "apps": [asdict(app) for app in apps]})


class ConnectorConnectView(GrowthBaseView):
    def post(self, request, org_slug: str, app: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        # The owner is about to sign in at the provider: read the result fresh afterwards.
        service.forget_connected(program.organization)
        try:
            return Response({"url": service.connect(program.organization, app)})
        except ConnectorError as exc:
            return _refused(exc)


class ConnectorDisconnectView(GrowthBaseView):
    def post(self, request, org_slug: str, app: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        try:
            removed = service.disconnect(program.organization, app)
        except ConnectorError as exc:
            return _refused(exc)
        return Response({"removed": removed})


class AppWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = AppWrite
        fields = [
            "id",
            "toolkit",
            "action",
            "action_name",
            "arguments",
            "summary",
            "status",
            "result_preview",
            "error",
            "created_at",
            "decided_at",
        ]
        read_only_fields = fields


class AppWriteListView(GrowthBaseView):
    def get(self, request, org_slug: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        return Response({"writes": AppWriteSerializer(writes.listing(program), many=True).data})


class AppWriteDecisionView(GrowthBaseView):
    """Approve or reject one proposed change. Owner only: an agency admin can read these
    but not decide them, the same rule as for drafts (``admin_writes`` stays off)."""

    def post(self, request, org_slug: str, write_id: int, decision: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        decide = writes.approve if decision == "approve" else writes.reject
        try:
            write = decide(program, write_id, request.user.email)
        except writes.WriteRefused as exc:
            return Response({"detail": str(exc), "code": "write_refused"}, status=status.HTTP_409_CONFLICT)
        return Response({"write": AppWriteSerializer(write).data})
