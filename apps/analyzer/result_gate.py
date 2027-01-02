"""Enforces the unpaid-account view of the results, on the server, for every analyzer route.

It is one middleware, not a check in each view, so a view added later cannot forget it. It follows
the owner of the brand named in the URL, never an email the caller claims. The section table and
the masking rules live in `apps.accounts.result_access`.
"""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse, JsonResponse

from apps.accounts import result_access
from apps.analyzer.models import AnalysisRun

ANALYZER_APP = "analyzer"
OK = 200
FORBIDDEN = 403
LOCKED_MESSAGE = "This is part of a paid plan. Choose a plan to unlock it."
MASK_ATTR = "signalor_mask_keep"


def _owner_email(slug: str) -> str | None:
    """The account that owns the brand a run belongs to, from the server's records."""
    run = AnalysisRun.objects.filter(slug=slug).select_related("organization").first()
    if run is None:
        return None
    organization = run.organization
    return ((organization.owner_email if organization else run.email) or "").strip().lower() or None


def _section(request: HttpRequest) -> str | None:
    match = request.resolver_match
    if match is None or match.app_name != ANALYZER_APP or "slug" not in match.kwargs:
        return None
    return result_access.section_for_route(match.url_name)


class ResultGateMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        return self.get_response(request)

    def process_view(self, request: HttpRequest, view_func, view_args, view_kwargs):
        section = _section(request)
        if section is None:
            return None
        email = _owner_email(view_kwargs["slug"])
        if email is None:
            return None  # unknown run: the view answers 404 as it always did
        state = result_access.request_state(email, section, request.method)
        if state == result_access.LOCKED:
            return JsonResponse(
                {
                    "error": LOCKED_MESSAGE,
                    "code": result_access.FEATURE_LOCKED_CODE,
                    "upgrade_required": True,
                },
                status=FORBIDDEN,
            )
        if state == result_access.BLURRED and request.method == "GET":
            setattr(request, MASK_ATTR, result_access.BLURRED_KEEP_ROWS)
        return None

    def process_template_response(self, request: HttpRequest, response):
        keep = getattr(request, MASK_ATTR, None)
        data = getattr(response, "data", None)
        if keep is not None and response.status_code == OK and data is not None:
            response.data = result_access.mask_payload(data, keep)
        return response
