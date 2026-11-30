from datetime import timedelta

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.analyzer.views._shared import _scoped_run
from core.permissions.throttling import PollingThrottle

from .collect.ingest import ALL_TIME
from .ledger.adapters import ADAPTERS, growth_actions
from .ledger.build import MAX_DAYS as MAX_LEDGER_DAYS
from .ledger.build import Extras, build_ledger, clamp_days, safe_citations, serialize
from .ledger.citations import citations_for
from .models import ActionOutcome
from .sales import clamp_sales_days, sales_summary
from .traffic import ai_visits, traffic_by_action
from .windows import window_rows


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
        since = now - timedelta(days=days)
        ledger = build_ledger(org, since, ADAPTERS)
        cited, cited_ok = safe_citations(citations_for, org, ledger.actions, since)
        visits = traffic_by_action(org, since, now)
        tracking = visits is not None
        visits = visits or {}

        outcomes = {o.action_id: o for o in ActionOutcome.objects.filter(organization=org)}

        def extras(a) -> Extras:
            return Extras(
                cited=cited.get(a.id), traffic=visits.get(a.id), tracking=tracking, outcome=outcomes.get(a.id)
            )

        return Response(
            {
                "actions": [serialize(a, now, extras(a)) for a in ledger.actions],
                "sources": {**ledger.sources, "citations": cited_ok, "visits": tracking},
                # Visits from AI answers that recommended the brand (null when no tracker).
                "summary": {"ai_visits": ai_visits(org, since, now)},
                "days": days,
            }
        )


class SalesView(APIView):
    """GET /api/signals/runs/s/<slug>/sales/?days=30 - Shopping > Insights: carts,
    checkouts, orders and revenue from tracked visits, by source and by action.
    Scoped like every run endpoint; null totals without a tracker."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        org = run.organization
        if org is None:
            return Response({"detail": "Run has no organization."}, status=status.HTTP_400_BAD_REQUEST)
        days = clamp_sales_days(request.query_params.get("days"))
        titles = {a.id: a.title for a in growth_actions(org, ALL_TIME)}
        return Response({"sales": sales_summary(org, days, timezone.now(), titles), "days": days})


class ActionWindowsView(APIView):
    """GET /api/signals/runs/s/<slug>/actions/<action_id>/windows/ - before vs after
    for one action (daily averages), loaded when its drawer opens. Scoped like every
    run endpoint; 404 for an action that isn't this brand's."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug, action_id):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        org = run.organization
        if org is None:
            return Response({"detail": "Run has no organization."}, status=status.HTTP_400_BAD_REQUEST)
        now = timezone.now()
        ledger = build_ledger(org, now - timedelta(days=MAX_LEDGER_DAYS), ADAPTERS)
        action = next((a for a in ledger.actions if a.id == action_id), None)
        if action is None:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response({"action_id": action.id, "windows": window_rows(org, action, now)})
