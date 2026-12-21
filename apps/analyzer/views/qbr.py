"""The white-label monthly report, as a PDF download."""

import logging

from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from ..services.qbr_report import build_context, render_pdf
from ._shared import _scoped_run

logger = logging.getLogger("apps")


class QbrReportView(APIView):
    """GET /runs/s/<slug>/report/qbr/?prepared_by=Acme Agency

    A PDF of the last 30 days: the Overview KPIs against the 30 before, the
    leaderboard, what went live and what is next. ``prepared_by`` prints the
    agency's own name in the header instead of ours (white-label)."""

    permission_classes = [AllowAny]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err:
            return err
        context = build_context(run, request.query_params.get("prepared_by", ""))
        try:
            pdf = render_pdf(context)
        except Exception:
            logger.exception("QBR PDF failed for run %s", run.pk)
            return Response(
                {"error": "Could not build the report."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="monthly-report-{slug}.pdf"'
        return response
