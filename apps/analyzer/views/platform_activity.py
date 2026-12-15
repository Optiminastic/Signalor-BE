"""GET /api/analyzer/platform/activity/: what's happening across every customer.

For Signalor staff listed in ``PLATFORM_VIEWER_EMAILS`` only (the read-only platform
viewer). It merges three things the database already records, newest first:

- ``signup``: a customer finished the account step (``AccountProfile`` created);
- ``brand``: a brand was onboarded (``Organization`` created);
- ``analysis_running`` / ``analysis_done`` / ``analysis_failed``: a brand's analysis.

Nothing is stored for the feed itself. Staff accounts are left out of it.
"""

from __future__ import annotations

from datetime import datetime

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import AccountProfile
from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization
from core.auth.identity import verified_email
from core.auth.platform_viewer import is_platform_viewer
from core.permissions.throttling import PollingThrottle

LIMIT = 30
RUNNING = {
    AnalysisRun.Status.PENDING,
    AnalysisRun.Status.CRAWLING,
    AnalysisRun.Status.ANALYZING,
    AnalysisRun.Status.SCORING,
}


def _brand(org: Organization | None) -> dict | None:
    if org is None:
        return None
    return {"id": org.id, "name": org.name, "slug": org.slug, "owner_email": org.owner_email}


def _event(kind: str, at: datetime, email: str, org: Organization | None = None) -> dict:
    return {"kind": kind, "at": at.isoformat(), "email": email, "brand": _brand(org)}


def _run_event(run: AnalysisRun) -> dict:
    if run.status in RUNNING:
        return _event("analysis_running", run.created_at, run.organization.owner_email, run.organization)
    kind = "analysis_failed" if run.status == AnalysisRun.Status.FAILED else "analysis_done"
    return _event(kind, run.updated_at, run.organization.owner_email, run.organization)


def recent_activity(staff: set[str]) -> list[dict]:
    """The latest ``LIMIT`` events across all customers, newest first."""
    signups = AccountProfile.objects.order_by("-created_at")[:LIMIT]
    brands = Organization.objects.order_by("-created_at")[:LIMIT]
    runs = (
        AnalysisRun.objects.filter(organization__isnull=False)
        .select_related("organization")
        .order_by("-updated_at")[:LIMIT]
    )
    events = [_event("signup", p.created_at, p.email) for p in signups]
    events += [_event("brand", o.created_at, o.owner_email, o) for o in brands]
    events += [_run_event(r) for r in runs]
    events = [e for e in events if e["email"].lower() not in staff]
    events.sort(key=lambda e: e["at"], reverse=True)
    return events[:LIMIT]


class PlatformActivityView(APIView):
    """Staff-only feed; 401 without a login, 403 for anyone not listed."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        email = verified_email(request)
        if not email:
            return Response({"error": "Authentication required."}, status=status.HTTP_401_UNAUTHORIZED)
        caller = getattr(request.user, "viewer", "") or email
        if not is_platform_viewer(caller):
            return Response({"error": "Staff only."}, status=status.HTTP_403_FORBIDDEN)
        from django.conf import settings

        staff = {e.lower() for e in settings.PLATFORM_VIEWER_EMAILS}
        return Response({"events": recent_activity(staff)})
