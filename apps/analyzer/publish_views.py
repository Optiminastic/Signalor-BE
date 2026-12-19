"""Publishing Content articles to the brand's own site.

Same access rule as the drafts (``draft_views._brand_run``): anyone who can see
the brand may read its publications; only its owner or an agency admin may send.
"""

from __future__ import annotations

from datetime import datetime

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from .draft_views import _brand_run
from .models import ArticlePublication, ContentDraft
from .services import article_publishing
from .services.article_publishing import RequestError, SendRequest

LIST_LIMIT = 100


def publication_json(p: ArticlePublication) -> dict:
    return {
        "id": p.id,
        "draft_id": p.draft_id,
        "title": p.draft.title or p.draft.topic,
        "platform": p.platform,
        "mode": p.mode,
        "status": p.status,
        "publish_at": p.publish_at.isoformat() if p.publish_at else None,
        "url": p.url,
        "edit_url": p.edit_url,
        "error": p.error,
        "live_ok": p.live_ok,
        "checked_at": p.checked_at.isoformat() if p.checked_at else None,
        "created_at": p.created_at.isoformat(),
    }


def _parse_when(raw) -> tuple[datetime | None, bool]:
    """(time, ok). An empty value is fine; a value that isn't a time is not."""
    if raw in (None, ""):
        return None, True
    when = parse_datetime(str(raw))
    if when is None:
        return None, False
    return (when if timezone.is_aware(when) else timezone.make_aware(when, timezone.utc)), True


class PublishTargetsView(APIView):
    """GET runs/s/<slug>/content/publish/targets/ → each platform and whether it's connected."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        return Response({"targets": article_publishing.targets(run.organization)})


class PublicationListView(APIView):
    """GET runs/s/<slug>/content/publications/ → the brand's sends, newest first."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        pubs = ArticlePublication.objects.filter(organization_id=run.organization_id).select_related("draft")
        return Response({"publications": [publication_json(p) for p in pubs[:LIST_LIMIT]]})


class DraftPublishView(APIView):
    """POST runs/s/<slug>/content/drafts/<id>/publications/ {platform, mode, publish_at?} → send it."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, draft_id):
        run, email, err = _brand_run(request, slug, write=True)
        if err:
            return err
        draft = ContentDraft.objects.filter(pk=draft_id, organization_id=run.organization_id).first()
        if draft is None:
            return Response({"detail": "Article not found."}, status=404)
        when, ok = _parse_when(request.data.get("publish_at"))
        if not ok:
            return Response({"detail": "That publish time isn't a valid date and time."}, status=400)
        req = SendRequest(
            platform=str(request.data.get("platform") or ""),
            mode=str(request.data.get("mode") or ArticlePublication.Mode.DRAFT),
            publish_at=when,
        )
        try:
            pub, created = article_publishing.request_send(draft, req, email)
        except RequestError as exc:
            return Response({"detail": str(exc)}, status=exc.status)
        code = status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK
        return Response(publication_json(pub), status=code)


class PublicationCheckView(APIView):
    """POST runs/s/<slug>/content/publications/<id>/check/ → does the published page load?"""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, publication_id):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        pub = (
            ArticlePublication.objects.filter(pk=publication_id, organization_id=run.organization_id)
            .select_related("draft")
            .first()
        )
        if pub is None:
            return Response({"detail": "Publication not found."}, status=404)
        if pub.status != ArticlePublication.Status.DONE or pub.mode == ArticlePublication.Mode.DRAFT:
            return Response({"detail": "Only a published page can be checked."}, status=409)
        from .services.article_senders import check_live

        check_live(pub)
        return Response(publication_json(pub))
