from datetime import timedelta

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.analyzer.views._shared import _scoped_run
from core.permissions.throttling import PollingThrottle

from .ledger.adapters import ADAPTERS
from .ledger.build import build_ledger, clamp_days, serialize


class ActionLedgerView(APIView):
    """GET /api/signals/runs/s/<slug>/actions/?days=90 - every action taken for the
    brand, from every source, newest first (Signals epic, Feature 2).

    Scoped like the other run endpoints: a verified caller only reaches their own
    brand (404 otherwise). Read-only.
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        org = run.organization
        if org is None:
            return Response({"detail": "Run has no organization."}, status=status.HTTP_400_BAD_REQUEST)

        days = clamp_days(request.query_params.get("days"))
        now = timezone.now()
        ledger = build_ledger(org, now - timedelta(days=days), ADAPTERS)
        return Response(
            {
                "actions": [serialize(a, now) for a in ledger.actions],
                "sources": ledger.sources,
                "days": days,
            }
        )
