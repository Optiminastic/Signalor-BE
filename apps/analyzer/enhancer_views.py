"""Page Enhancer endpoints: suggestions for one of the brand's pages, applying them, undo and checks.

Access follows the drafts (``draft_views._brand_run``): anyone who can see the
brand may read; only its owner or an agency admin may run the enhancer or change
the live site.
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from .draft_views import _brand_run
from .models import PageEdit, PageEnhancement
from .services import page_edits, page_enhancements
from .services.page_edits import EditRequestError
from .services.page_enhancements import EnhanceRequestError

LIST_LIMIT = 30


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def edit_json(e: PageEdit) -> dict:
    return {
        "id": e.id,
        "suggestion_id": e.suggestion_id,
        "original_text": e.original_text,
        "new_text": e.new_text,
        "status": e.status,
        "live_ok": e.live_ok,
        "error": e.error,
        "applied_at": _iso(e.applied_at),
        "undone_at": _iso(e.undone_at),
        "created_at": e.created_at.isoformat(),
    }


def enhancement_json(x: PageEnhancement, *, detail: bool = False) -> dict:
    data = {
        "id": x.id,
        "url": x.url,
        "title": x.title,
        "status": x.status,
        "error": x.error,
        "suggestion_count": len(x.suggestions or []),
        "applied_count": sum(1 for e in x.edits.all() if e.status == PageEdit.Status.APPLIED),
        "created_at": x.created_at.isoformat(),
    }
    if detail:
        data |= {
            "suggestions": x.suggestions,
            "check_passed": x.check_passed,
            "check_issues": x.check_issues,
            "edits": [edit_json(e) for e in x.edits.all()],
        }
    return data


class EnhancementListView(APIView):
    """GET → the brand's recent enhancer runs. POST {url} → start one (202), or the one already running (200)."""

    permission_classes = [AllowAny]

    def get_throttles(self):
        return [ExpensiveThrottle()] if self.request.method == "POST" else [PollingThrottle()]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        page_enhancements.expire_stale(run.organization_id)
        rows = PageEnhancement.objects.filter(organization_id=run.organization_id).prefetch_related("edits")
        return Response({"enhancements": [enhancement_json(x) for x in rows[:LIST_LIMIT]]})

    def post(self, request, slug):
        run, email, err = _brand_run(request, slug, write=True)
        if err:
            return err
        try:
            enh, created = page_enhancements.request_enhancement(
                run, str(request.data.get("url") or ""), email
            )
        except EnhanceRequestError as exc:
            return Response({"detail": str(exc)}, status=exc.status)
        code = status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK
        return Response(enhancement_json(enh, detail=True), status=code)


def _enhancement(run, enhancement_id: int) -> PageEnhancement | None:
    return (
        PageEnhancement.objects.filter(pk=enhancement_id, organization_id=run.organization_id)
        .select_related("analysis_run__organization")
        .prefetch_related("edits")
        .first()
    )


class EnhancementDetailView(APIView):
    """GET → one run with its suggestions, fact check and edits."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug, enhancement_id):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        page_enhancements.expire_stale(run.organization_id)
        enh = _enhancement(run, enhancement_id)
        if enh is None:
            return Response({"detail": "Not found."}, status=404)
        return Response(enhancement_json(enh, detail=True))


class EnhancementApplyView(APIView):
    """POST {suggestion_id, text?} → put this exact text on the live page in place of the block."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, enhancement_id):
        run, email, err = _brand_run(request, slug, write=True)
        if err:
            return err
        enh = _enhancement(run, enhancement_id)
        if enh is None:
            return Response({"detail": "Not found."}, status=404)
        try:
            suggestion_id = int(request.data.get("suggestion_id"))
        except (TypeError, ValueError):
            return Response({"detail": "suggestion_id is required."}, status=400)
        try:
            edit, created = page_edits.request_apply(
                enh, suggestion_id, str(request.data.get("text") or ""), email
            )
        except EditRequestError as exc:
            return Response({"detail": str(exc)}, status=exc.status)
        return Response(edit_json(edit), status=status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK)


def _edit(run, edit_id: int) -> PageEdit | None:
    return (
        PageEdit.objects.filter(pk=edit_id, organization_id=run.organization_id)
        .select_related("enhancement__analysis_run__organization")
        .first()
    )


class EditUndoView(APIView):
    """POST → put the original text back."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, edit_id):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        edit = _edit(run, edit_id)
        if edit is None:
            return Response({"detail": "Not found."}, status=404)
        try:
            edit = page_edits.request_undo(edit)
        except EditRequestError as exc:
            return Response({"detail": str(exc)}, status=exc.status)
        return Response(edit_json(edit), status=status.HTTP_202_ACCEPTED)


class EditCheckView(APIView):
    """POST → read the live page and update whether the change is on it."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, edit_id):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        edit = _edit(run, edit_id)
        if edit is None:
            return Response({"detail": "Not found."}, status=404)
        try:
            edit = page_edits.check(edit)
        except EditRequestError as exc:
            return Response({"detail": str(exc)}, status=exc.status)
        return Response(edit_json(edit))
