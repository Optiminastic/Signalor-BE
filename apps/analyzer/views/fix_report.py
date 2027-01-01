"""What to fix, by group, and the same list as an Excel file."""

from __future__ import annotations

import logging

from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from ..services import fix_report, fix_sheet
from ._shared import _scoped_run

logger = logging.getLogger("apps")

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class FixListView(APIView):
    """GET runs/s/<slug>/fixes/: every open fix with its proof; steps follow the owner's plan."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug: str) -> Response:
        run, err = _scoped_run(request, slug)
        if err:
            return err
        return Response(fix_report.build(run))


class FixReportView(APIView):
    """GET runs/s/<slug>/fixes/report/: the same list as an Excel file."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def get(self, request, slug: str) -> HttpResponse | Response:
        run, err = _scoped_run(request, slug)
        if err:
            return err
        try:
            workbook = fix_sheet.build_workbook(fix_report.sheet_context(run))
        except Exception:
            logger.exception("Fix list Excel file failed for run %s", run.pk)
            return Response(
                {"error": "Could not build the file."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
        response = HttpResponse(workbook, content_type=XLSX)
        response["Content-Disposition"] = f'attachment; filename="fixes-{slug}.xlsx"'
        return response
