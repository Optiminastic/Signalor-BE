"""The API explorer: a local page that lists every API and calls it.

Off unless ``API_EXPLORER_ENABLED`` is true (default off; on in development).
When off, both URLs are a plain 404, so production never reveals the route list."""

from __future__ import annotations

from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET

from .routes import api_routes


def _require_enabled() -> None:
    if not getattr(settings, "API_EXPLORER_ENABLED", False):
        raise Http404


@require_GET
@ensure_csrf_cookie  # POSTs from the page carry it, so signed-in admin sessions work too
def explorer_page(request: HttpRequest) -> HttpResponse:
    _require_enabled()
    return render(request, "devtools/api_explorer.html")


@require_GET
def explorer_routes(request: HttpRequest) -> JsonResponse:
    _require_enabled()
    return JsonResponse({"routes": api_routes()})
