"""Article templates for the Content page: a brand's saved article setups.

Same access rule as the drafts (``draft_views._brand_run``): anyone who can see
the brand may read its templates; only its owner or an agency admin may change them.
"""

from __future__ import annotations

from django.db import IntegrityError
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import PollingThrottle

from .draft_views import _brand_run
from .models import ArticleTemplate
from .services.article_settings import ArticleSettings, SettingsError, parse_settings

MAX_TEMPLATES = 30
NAME_MAX = 80


def template_json(t: ArticleTemplate) -> dict:
    return {
        "id": t.id,
        "name": t.name,
        "settings": parse_settings(t.settings).model_dump(),
        "updated_at": t.updated_at.isoformat(),
    }


def _name(raw) -> str:
    return " ".join(str(raw or "").split())[:NAME_MAX]


def _settings_or_error(raw):
    try:
        return parse_settings(raw).model_dump(), None
    except SettingsError as exc:
        return None, Response({"detail": str(exc), "code": "bad_settings"}, status=400)


def _template(run, template_id: int) -> ArticleTemplate | None:
    return ArticleTemplate.objects.filter(pk=template_id, organization_id=run.organization_id).first()


_DUPLICATE = {"detail": "A template with that name already exists.", "code": "duplicate_name"}


class ArticleTemplateListView(APIView):
    """GET  runs/s/<slug>/content/templates/ → the brand's templates plus the default settings.
    POST runs/s/<slug>/content/templates/ {name, settings} → save a new template."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        templates = ArticleTemplate.objects.filter(organization_id=run.organization_id)
        return Response(
            {"templates": [template_json(t) for t in templates], "defaults": ArticleSettings().model_dump()}
        )

    def post(self, request, slug):
        run, email, err = _brand_run(request, slug, write=True)
        if err:
            return err
        name = _name(request.data.get("name"))
        if not name:
            return Response({"detail": "Give the template a name."}, status=400)
        settings, err = _settings_or_error(request.data.get("settings"))
        if err:
            return err
        if ArticleTemplate.objects.filter(organization_id=run.organization_id).count() >= MAX_TEMPLATES:
            return Response({"detail": f"A brand can keep up to {MAX_TEMPLATES} templates."}, status=400)
        try:
            template = ArticleTemplate.objects.create(
                organization_id=run.organization_id, name=name, settings=settings, created_by=email
            )
        except IntegrityError:
            return Response(_DUPLICATE, status=400)
        return Response(template_json(template), status=status.HTTP_201_CREATED)


class ArticleTemplateDetailView(APIView):
    """PATCH  runs/s/<slug>/content/templates/<id>/ {name?, settings?} → edit.
    DELETE runs/s/<slug>/content/templates/<id>/ → remove (articles keep their own copy)."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def patch(self, request, slug, template_id):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        template = _template(run, template_id)
        if template is None:
            return Response({"detail": "Template not found."}, status=404)
        if "name" in request.data:
            template.name = _name(request.data.get("name"))
            if not template.name:
                return Response({"detail": "Give the template a name."}, status=400)
        if "settings" in request.data:
            template.settings, err = _settings_or_error(request.data.get("settings"))
            if err:
                return err
        try:
            template.save()
        except IntegrityError:
            return Response(_DUPLICATE, status=400)
        return Response(template_json(template))

    def delete(self, request, slug, template_id):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        deleted, _ = ArticleTemplate.objects.filter(
            pk=template_id, organization_id=run.organization_id
        ).delete()
        if not deleted:
            return Response({"detail": "Template not found."}, status=404)
        return Response(status=status.HTTP_204_NO_CONTENT)
