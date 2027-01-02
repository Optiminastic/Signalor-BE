"""What to fix, by group, and the same list as an Excel file."""

from __future__ import annotations

import logging

from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from ..services import fix_report, fix_sheet, page_rewrites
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


class FixRewritesView(APIView):
    """POST runs/s/<slug>/fixes/<id>/rewrites/: ready texts for each page of one fix.

    Part of the paid content tools: the `content-` route name puts it behind the result gate.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug: str, rec_id: int) -> Response:
        run, err = _scoped_run(request, slug)
        if err:
            return err
        rec = run.recommendations.filter(pk=rec_id).first()
        if rec is None:
            return Response({"error": "Action not found."}, status=status.HTTP_404_NOT_FOUND)
        try:
            pages = page_rewrites.write_for(run, rec)
        except page_rewrites.PageRewriteError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        lead = page_rewrites.lead_field(rec)
        # `rewrites` is the older shape, for pages opened before the website was updated.
        rewrites = {url: page["new"][lead] for url, page in pages.items() if lead in page["new"]}
        return Response({"pages": pages, "rewrites": rewrites})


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
