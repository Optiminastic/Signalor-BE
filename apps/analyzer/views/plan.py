"""The Plan tab API (.planning/specs/plan-tab.md, v1): read, add, share, verify.

Every endpoint resolves the brand from the run slug with ``_scoped_run``; a
deliverable id is always looked up inside that brand, so a guessed id is a 404."""

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from ..models import PlanDeliverable
from ..serializers.plan import CreateDeliverablesSerializer
from ..services import plan as plan_service
from ..services import plan_share_notify as share_notify
from ._shared import _scoped_run


def _deliverable(run, pk: int) -> PlanDeliverable:
    return get_object_or_404(
        PlanDeliverable, pk=pk, organization_id=run.organization_id, deleted_at__isnull=True
    )


class PlanView(APIView):
    """GET /runs/s/<slug>/plan/ - deliverables built from the brand's Actions."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err:
            return err
        if not run.organization_id:
            return Response({"awaiting_client": 0, "deliverables": []})
        return Response(plan_service.plan_payload(run))


class PlanDeliverablesView(APIView):
    """POST /runs/s/<slug>/plan/deliverables/ - add deliverables planned by hand.

    Body: {"deliverables": [{"title", "pillar", "owner", "shared_at"?}, ...]} (up to 200).
    201 with {"created": [...], "skipped": [titles already in the plan]}.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err:
            return err
        if not run.organization_id:
            return Response({"error": "This analysis has no brand."}, status=status.HTTP_400_BAD_REQUEST)
        body = CreateDeliverablesSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        email = getattr(request.user, "email", "") or ""
        result = plan_service.create_deliverables(run, body.validated_data["deliverables"], email)
        return Response(result, status=status.HTTP_201_CREATED)


class PlanShareView(APIView):
    """POST /runs/s/<slug>/plan/deliverables/<id>/share/ - mark shared with the client."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, pk):
        run, err = _scoped_run(request, slug)
        if err:
            return err
        email = share_notify.clean_email(request.data.get("client_email"))
        if email is None:
            return Response({"detail": "Enter a valid client email address."}, status=400)
        deliverable = _deliverable(run, pk)
        first_share = deliverable.shared_at is None
        deliverable = plan_service.share(deliverable)
        sent = share_notify.notify_shared(deliverable, email) if first_share else {}
        return Response({**plan_service.serialize(deliverable), "notified": sent})


class PlanVerifyView(APIView):
    """POST /runs/s/<slug>/plan/deliverables/<id>/verify/ - re-check the linked Actions live."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, pk):
        run, err = _scoped_run(request, slug)
        if err:
            return err
        return Response(plan_service.verify(_deliverable(run, pk)))
