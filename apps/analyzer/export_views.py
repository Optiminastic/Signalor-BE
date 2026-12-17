"""Export finished articles as a WordPress import file, for sites with no publishing API.

Anyone who can see the brand may export (``_brand_run(write=False)``): the file is
the same text they can already read and download one article at a time.
"""

from __future__ import annotations

from django.utils.text import slugify
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import ExpensiveThrottle

from .draft_views import _brand_run
from .services import article_export


def _ids(raw: str) -> list[int]:
    found = []
    for part in (raw or "").split(",")[: article_export.MAX_ARTICLES]:
        if part.strip().isdigit():
            found.append(int(part))
    return found


class ArticleExportView(APIView):
    """GET runs/s/<slug>/content/export/?ids=1,2,3 → {filename, content, count}."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        drafts = article_export.finished(run.organization, _ids(request.query_params.get("ids", "")))
        if not drafts:
            return Response({"detail": "Pick at least one finished article."}, status=400)
        return Response(
            {
                "filename": f"{slugify(run.organization.name)[:60] or 'brand'}-articles.xml",
                "content": article_export.wxr(run.organization, drafts),
                "count": len(drafts),
            }
        )
