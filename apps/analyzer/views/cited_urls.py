"""GET /runs/s/<slug>/cited-urls/?days=30: the pages AI answers cite for a brand."""

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from ..models import PromptCitation
from ..services.cited_page_inspector import inspect_cited_page
from ..services.cited_urls import cited_urls, page_key, site_totals
from ..services.prompt_kpis import DEFAULT_DAYS, MAX_DAYS, latest_answer_ids, window_for_days
from ._shared import _scoped_run


def _days(params) -> int | None:
    """The period in days (1-365, default 30), or None when it isn't a valid number."""
    raw = params.get("days", str(DEFAULT_DAYS))
    if not raw.isdigit() or not 1 <= int(raw) <= MAX_DAYS:
        return None
    return int(raw)


class CitedUrlsView(APIView):
    """Each page cited in the brand's tracked AI answers in the last `days`: whose page
    it is, how often and by which engines and prompts, and whether that rose, fell, is
    new or was lost against the previous period. Formulas: services/cited_urls.py."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err:
            return err
        days = _days(request.query_params)
        if days is None:
            return Response(
                {"error": f"days must be a whole number from 1 to {MAX_DAYS}"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response({"days": days, **cited_urls(run, window_for_days(days))})


INSPECT_DAYS = 90
MAX_ANSWERS = 20


def _cited_answers(run, url: str, engine: str) -> dict | None:
    """The stored answers that cited ``url``, their prompts, the brand's own page cited
    alongside it, and how often the whole site is cited.

    None means the page is not cited in the brand's tracked answers, so it is not inspected.
    """
    ids = latest_answer_ids(run, window_for_days(INSPECT_DAYS))
    rows = PromptCitation.objects.filter(prompt_result_id__in=ids)
    if engine:
        rows = rows.filter(prompt_result__engine=engine)
    key = page_key(url)
    cited = [r for r in rows.select_related("prompt_result__prompt_track") if page_key(r.url) == key]
    answers = list({r.prompt_result.response_text for r in cited if r.prompt_result.response_text})
    prompts = {r.prompt_result_id for r in cited}
    own = rows.filter(prompt_result_id__in=prompts, is_brand=True).values_list("url", flat=True).first()
    if not answers:
        return None
    return {
        "answers": answers[:MAX_ANSWERS],
        "own_url": own or run.url,
        "prompts": sorted({r.prompt_result.prompt_track.prompt_text for r in cited}),
        "site": site_totals(list(rows.values_list("prompt_result_id", flat=True)), cited[0].domain),
    }


class CitedPageInspectView(APIView):
    """GET /runs/s/<slug>/cited-urls/inspect/?url=&engine=: why AI cited this page.

    Only pages the brand's own tracked answers cite can be inspected, so this cannot be
    used to make the server fetch arbitrary addresses.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err:
            return err
        url = (request.query_params.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return Response({"error": "url must be a full web address"}, status=status.HTTP_400_BAD_REQUEST)
        cited = _cited_answers(run, url, (request.query_params.get("engine") or "").strip())
        if cited is None:
            return Response(
                {"error": "That page is not cited in your tracked answers."},
                status=status.HTTP_404_NOT_FOUND,
            )
        page = inspect_cited_page(url, cited["answers"], cited["own_url"], cited["prompts"])
        return Response({**page, "site": cited["site"]})
