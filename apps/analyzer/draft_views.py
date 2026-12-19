"""Content page drafts: write a new page for a brand action, then review and edit it.

Ownership-checked like ``agent_views``: the caller must be able to see the run's
brand to read drafts, and must be its owner or an agency admin to create or edit.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.text import get_valid_filename
from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.organizations.models import BrandProfile
from core.auth.identity import resolve_request_email
from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from .access import accessible_org_ids, writable_org_ids
from .agent_plan import sow_action_ids
from .models import AnalysisRun, ArticleTemplate, ContentDraft, ContentGap, UserAction
from .services import (
    article_settings,
    content_calendar,
    content_drafts,
    content_gaps,
    content_page,
    content_publish,
    llms_txt,
    page_enhancer,
    page_findings,
    page_preview,
    page_section_audit,
    wireframe_enhance,
    wireframe_sheet,
)

TITLE_MAX = 300
WIREFRAME_MAX_BYTES = 2 * 1024 * 1024
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MARKDOWN_MAX = 60_000

_NOT_FOUND = Response({"detail": "Brand not found for this account.", "code": "not_found"}, status=404)


def _brand_run(request, slug: str, *, write: bool):
    """(run, email, None) when the caller may use the run's brand, else (None, None, error)."""
    email, err = resolve_request_email(request)
    if err:
        return None, None, err
    run = get_object_or_404(AnalysisRun.objects.select_related("organization"), slug=slug)
    allowed = writable_org_ids(email) if write else accessible_org_ids(email)
    if not (run.organization_id and run.organization_id in allowed):
        return None, None, Response(_NOT_FOUND.data, status=status.HTTP_404_NOT_FOUND)
    return run, email, None


def _chosen_prompts(run, data):
    """(gap, prompts, error). The prompts come from the brand's own open gap, never from
    the request's text; ``prompts`` (texts) may narrow them to the ones the owner ticked."""
    raw = data.get("gap_id")
    if raw in (None, ""):
        return None, [], None
    try:
        gap_pk = int(raw)
    except (TypeError, ValueError):
        return None, [], Response({"detail": "gap_id must be a number."}, status=400)
    gap = ContentGap.objects.filter(
        pk=gap_pk, organization_id=run.organization_id, status=ContentGap.Status.OPEN
    ).first()
    if gap is None:
        return None, [], Response({"detail": "Those prompts aren't open any more."}, status=404)
    prompts = content_drafts.prompt_list(gap.prompts)
    # The ticked ones, matched against the gap's own prompts (unknown text is ignored).
    wanted = {str(t).strip() for t in data.get("prompts") or [] if str(t).strip()}
    if wanted:
        prompts = [p for p in prompts if p["text"] in wanted]
    if not prompts:
        return None, [], Response({"detail": "Pick at least one prompt."}, status=400)
    return gap, prompts[: content_drafts.MAX_DRAFT_PROMPTS], None


def _parse_day(raw, *, allow_empty: bool = False):
    """(date or None, error response or None) for a YYYY-MM-DD calendar day."""
    if raw in (None, "") and allow_empty:
        return None, None
    try:
        day = date.fromisoformat(str(raw))
    except ValueError:
        return None, Response({"detail": "Give the day as YYYY-MM-DD."}, status=400)
    try:
        content_calendar.check_day(day)
    except content_calendar.CalendarError as exc:
        return None, Response({"detail": str(exc)}, status=400)
    return day, None


def _summary(d: ContentDraft, sow_ids: frozenset[int] = frozenset()) -> dict:
    return {
        "id": d.id,
        "topic": d.topic,
        "title": d.title,
        "status": d.status,
        "check_passed": d.check_passed,
        "action_id": d.action_id,
        "in_sow": d.action_id in sow_ids,
        "prompt_count": len(d.prompts or []),
        "prompts_answered": d.prompts_answered,
        "scheduled_for": d.scheduled_for.isoformat() if d.scheduled_for else None,
        "keyword": d.keyword,
        "search_volume": d.search_volume,
        "keyword_difficulty": d.keyword_difficulty,
        "funnel": d.funnel or {},
        "published_url": d.published_url,
        "language": d.language or "en",
        "template_id": d.template_id,
        "translation_of": d.translation_of_id,
        "is_article": bool(d.settings),
        "created_at": d.created_at.isoformat(),
        "updated_at": d.updated_at.isoformat(),
    }


def _detail(d: ContentDraft) -> dict:
    return {
        **_summary(d),
        "meta_description": d.meta_description,
        "markdown": d.markdown,
        "check_issues": d.check_issues,
        "prompts": content_drafts.prompt_list(d.prompts),
        "include_faq": d.include_faq,
        "funnel": d.funnel or {},
        "has_faq": bool(d.faq),
        "published_at": d.published_at.isoformat() if d.published_at else None,
        "cms_edit_url": d.cms_edit_url,
        "author": _author(d),
        "error": d.error,
        "settings": d.settings or {},
        "extras": d.extras or {},
        "translations": [
            {"id": t.id, "language": t.language, "status": t.status} for t in d.translations.all()
        ],
        "publications": [_publication(p) for p in d.publications.select_related("draft")[:10]],
    }


def _author(d: ContentDraft) -> dict | None:
    """The brand's byline from its Brand Profile; None until a person sets one."""
    profile = BrandProfile.objects.filter(organization_id=d.organization_id).only("author").first()
    author = (profile.author if profile else None) or {}
    return {"name": author["name"], "bio": author.get("bio", "")} if author.get("name") else None


def _publication(p) -> dict:
    from .publish_views import publication_json  # it imports this module

    return publication_json(p)


def _article_setup(run, data) -> tuple[dict, Response | None]:
    """Template and settings for an article ({} keeps the plain Content page draft).

    The template's settings, then any changes for this one article, validated and
    copied onto the draft so later template edits don't change it."""
    template_id, raw = data.get("template_id"), data.get("settings")
    if template_id in (None, "") and raw is None:
        return {}, None
    template = None
    if template_id not in (None, ""):
        try:
            template = ArticleTemplate.objects.filter(
                pk=int(template_id), organization_id=run.organization_id
            ).first()
        except (TypeError, ValueError):
            template = None
        if template is None:
            return {}, Response({"detail": "Template not found for this brand."}, status=404)
    if raw is not None and not isinstance(raw, dict):
        return {}, Response({"detail": "Settings must be an object.", "code": "bad_settings"}, status=400)
    try:
        settings = article_settings.parse_settings(
            article_settings.merge(template.settings if template else {}, raw or {})
        )
    except article_settings.SettingsError as exc:
        return {}, Response({"detail": str(exc), "code": "bad_settings"}, status=400)
    keyword = " ".join(str(data.get("keyword") or "").split())[:200]
    return {
        "template": template,
        "settings": settings.model_dump(),
        "language": settings.content.language,
        "keyword": keyword,
    }, None


class ContentDraftListView(APIView):
    """GET  runs/s/<slug>/content/drafts/  → the brand's drafts, newest first.
    POST runs/s/<slug>/content/drafts/ {action_id} | {topic} → start writing a draft.

    For an action that already has a draft being written or ready, POST returns
    that draft (200) instead of writing a second one; a failed one is retried.
    """

    permission_classes = [AllowAny]

    def get_throttles(self):
        return [ExpensiveThrottle()] if self.request.method == "POST" else [PollingThrottle()]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        drafts = ContentDraft.objects.filter(organization_id=run.organization_id)[:100]
        sow_ids = sow_action_ids(run)
        return Response({"drafts": [_summary(d, sow_ids) for d in drafts]})

    def post(self, request, slug):
        run, email, err = _brand_run(request, slug, write=True)
        if err:
            return err
        action = None
        action_id = request.data.get("action_id")
        if action_id not in (None, ""):
            try:
                action_pk = int(action_id)
            except (TypeError, ValueError):
                return Response({"detail": "action_id must be a number."}, status=400)
            action = UserAction.objects.filter(
                pk=action_pk, analysis_run__organization_id=run.organization_id
            ).first()
            if action is None:
                return Response({"detail": "Action not found for this brand."}, status=404)
            existing = (
                ContentDraft.objects.filter(action=action).exclude(status=ContentDraft.Status.FAILED).first()
            )
            if existing:
                return Response(_detail(existing), status=200)
            topic = content_drafts.topic_for_action(action)
        else:
            topic = str(request.data.get("topic") or "").strip()[: content_drafts.TOPIC_MAX_CHARS]
        gap, prompts, gap_err = _chosen_prompts(run, request.data)
        if gap_err:
            return gap_err
        topic = topic or (gap.topic[: content_drafts.TOPIC_MAX_CHARS] if gap else "")
        if not topic:
            return Response({"detail": "Give an action_id, a topic or prompts to answer."}, status=400)

        setup, err = _article_setup(run, request.data)
        if err:
            return err
        day = None
        if request.data.get("scheduled_for") not in (None, ""):
            if not setup:
                return Response({"detail": "Pick a template or settings to plan an article."}, status=400)
            day, bad = _parse_day(request.data.get("scheduled_for"))
            if bad:
                return bad
        draft = ContentDraft.objects.create(
            organization_id=run.organization_id,
            analysis_run=run,
            action=action,
            topic=topic,
            created_by=email,
            scheduled_for=day,
            status=ContentDraft.Status.QUEUED if day else ContentDraft.Status.GENERATING,
            prompts=prompts,
            **setup,
        )
        if gap:
            ContentGap.objects.filter(pk=gap.pk, status=ContentGap.Status.OPEN).update(
                status=ContentGap.Status.DRAFTED, draft=draft
            )
        if content_calendar.write_now(draft):
            content_drafts.start_generation(draft.id)
        return Response(_detail(draft), status=status.HTTP_202_ACCEPTED)


class ArticleProposedEditView(APIView):
    """POST runs/s/<slug>/content/drafts/<id>/proposed-edit/ {id, decision: keep|discard}.

    Keeps or discards the Agent's pending edit of the article, by that edit's id only.
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def post(self, request, slug, draft_id):
        from .services import article_revise

        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        decision = str(request.data.get("decision") or "")
        if decision not in ("keep", "discard"):
            return Response({"detail": "decision must be keep or discard."}, status=400)
        try:
            draft = article_revise.decide(
                draft_id, run.organization_id, str(request.data.get("id") or ""), keep=decision == "keep"
            )
        except LookupError:
            return Response({"detail": "Draft not found."}, status=404)
        except article_revise.ReviseError as exc:
            return Response({"detail": str(exc)}, status=409)
        return Response(_detail(draft))


class ContentDraftDetailView(APIView):
    """GET   runs/s/<slug>/content/drafts/<id>/ → one draft (poll while generating).
    PATCH runs/s/<slug>/content/drafts/<id>/ {title?, markdown?} → save edits.
    DELETE runs/s/<slug>/content/drafts/<id>/ → remove it (not while it's being written).
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def _draft(self, run, draft_id):
        return ContentDraft.objects.filter(pk=draft_id, organization_id=run.organization_id).first()

    def get(self, request, slug, draft_id):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        draft = self._draft(run, draft_id)
        if draft is None:
            return Response({"detail": "Draft not found."}, status=404)
        return Response(_detail(draft))

    def delete(self, request, slug, draft_id):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        draft = self._draft(run, draft_id)
        if draft is None:
            return Response({"detail": "Draft not found."}, status=404)
        if draft.status == ContentDraft.Status.GENERATING:
            return Response({"detail": "Wait until the agent finishes writing it."}, status=409)
        # A gap that this draft answered goes back to the open ideas.
        ContentGap.objects.filter(draft=draft, status=ContentGap.Status.DRAFTED).update(
            status=ContentGap.Status.OPEN, draft=None
        )
        draft.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    def patch(self, request, slug, draft_id):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        draft = self._draft(run, draft_id)
        if draft is None:
            return Response({"detail": "Draft not found."}, status=404)
        fields = []
        if "scheduled_for" in request.data:
            day, bad = _parse_day(request.data.get("scheduled_for"), allow_empty=True)
            if bad:
                return bad
            draft.scheduled_for = day
            fields.append("scheduled_for")
        text_edit = "title" in request.data or "markdown" in request.data
        if text_edit and draft.status not in (ContentDraft.Status.READY, ContentDraft.Status.PUBLISHED):
            return Response({"detail": "Only a finished draft can be edited."}, status=409)
        if "title" in request.data:
            title = str(request.data.get("title") or "").strip()
            if not title or len(title) > TITLE_MAX:
                return Response({"detail": f"Title must be 1 to {TITLE_MAX} characters."}, status=400)
            draft.title = title
            fields.append("title")
        if "markdown" in request.data:
            markdown = str(request.data.get("markdown") or "")
            if len(markdown) > MARKDOWN_MAX:
                return Response({"detail": "The draft is too long."}, status=400)
            draft.markdown = markdown
            fields.append("markdown")
        if "include_faq" in request.data:
            if draft.status not in (ContentDraft.Status.READY, ContentDraft.Status.PUBLISHED):
                draft.include_faq = bool(request.data.get("include_faq"))  # applies when it's written
                fields.append("include_faq")
            else:
                draft.include_faq = bool(request.data.get("include_faq"))
                draft.markdown = content_page.set_faq(draft.markdown, draft.faq, include=draft.include_faq)
                fields += ["include_faq", "markdown"]
        elif "markdown" in fields:
            draft.markdown = content_page.rebuild_contents(draft.markdown)
        if not fields:
            return Response({"detail": "Nothing to save."}, status=400)
        draft.save(update_fields=[*dict.fromkeys(fields), "updated_at"])
        return Response(_detail(draft))


class PageEnhanceView(APIView):
    """POST runs/s/<slug>/content/enhance/ {url} → copy suggestions for one of the brand's pages.

    Owners and agency admins only (it costs an LLM call and leads to live-site edits).
    Nothing is applied here; the editor applies the ones the person picks.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        url = str(request.data.get("url") or "").strip()
        if not url:
            return Response({"detail": "url is required."}, status=400)
        try:
            return Response(page_enhancer.enhance_page(run, url))
        except page_enhancer.PageEnhancerError as exc:
            return Response({"detail": str(exc)}, status=400)


class PageSectionsView(APIView):
    """Page Enhancer by section for one of the brand's pages.

    GET  runs/s/<slug>/content/sections/?url=  -> the saved audit, or {"audit": null}.
    POST runs/s/<slug>/content/sections/ {url} -> scan the page now (costs an LLM call,
         so owners and agency admins only) and save the result.
    Only the page's readable text is used; its CSS and JavaScript are never read.
    """

    permission_classes = [AllowAny]

    def get_throttles(self):
        throttle = ExpensiveThrottle if self.request.method == "POST" else PollingThrottle
        return [throttle()]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        url = str(request.query_params.get("url") or "").strip()
        if not url:
            return Response({"detail": "url is required."}, status=400)
        return Response(
            {
                "audit": page_section_audit.saved_audit(run, url),
                "findings": page_findings.page_findings(run, url),
            }
        )

    def post(self, request, slug):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        url = str(request.data.get("url") or "").strip()
        if not url:
            return Response({"detail": "url is required."}, status=400)
        try:
            return Response({"audit": page_section_audit.audit_page(run, url)})
        except page_enhancer.PageEnhancerError as exc:
            return Response({"detail": str(exc)}, status=400)


class PageSectionPagesView(APIView):
    """GET runs/s/<slug>/content/sections/pages/ -> the brand's pages with their saved scores."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        return Response({"pages": page_section_audit.pages_with_scores(run)})


class PageSectionPreviewView(APIView):
    """GET runs/s/<slug>/content/sections/preview/?url= -> a script-free copy of a brand page.

    Only pages on the brand's own site. The copy has no scripts or inline handlers and is
    cached for an hour, so the Page Enhancer can show the page as it looks, fast."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        url = (request.query_params.get("url") or "").strip()
        if not url or not run.url or not page_preview.same_site(run.url, url):
            return Response({"detail": "Pick a page on this brand's site."}, status=400)
        try:
            html = page_preview.preview_html(url)
        except page_preview.PreviewError as exc:
            # 422, not 502: Cloudflare replaces a 5xx with its own page and drops CORS
            # headers, so the browser only saw "Cannot reach the server".
            return Response({"detail": str(exc)}, status=422)
        return Response({"url": url, "html": html})


class OwnerFactsView(APIView):
    """POST runs/s/<slug>/content/sections/facts/ {text} -> save facts the agent asked for.

    Owners and agency admins only. The next Page Enhancer scan reads them, and the fact
    check accepts them as the brand's own facts."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def post(self, request, slug):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        try:
            facts = page_findings.add_owner_fact(run.organization, request.data.get("text"))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response({"facts": len(facts)})


class LlmsTxtDraftView(APIView):
    """POST runs/s/<slug>/content/llms-txt/ -> an agent-drafted llms.txt for the brand's site.

    Owners and agency admins only (it costs an LLM call). Nothing is published: the
    person reviews it and copies or downloads it.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        try:
            return Response(llms_txt.draft_llms_txt(run))
        except llms_txt.LlmsTxtError as exc:
            return Response({"detail": str(exc)}, status=400)


def _gap(g: ContentGap) -> dict:
    return {
        "id": g.id,
        "topic": g.topic,
        "prompts": content_drafts.prompt_list(g.prompts),
        "status": g.status,
        "draft_id": g.draft_id,
        "created_at": g.created_at.isoformat(),
    }


class ContentGapListView(APIView):
    """GET runs/s/<slug>/content/gaps/ → the brand's open gaps (topics with uncovered prompts)."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        gaps = ContentGap.objects.filter(organization_id=run.organization_id, status=ContentGap.Status.OPEN)
        latest = (
            ContentGap.objects.filter(organization_id=run.organization_id).order_by("-created_at").first()
        )
        return Response(
            {
                "gaps": [_gap(g) for g in gaps],
                "refreshed_at": latest.created_at.isoformat() if latest else None,
            }
        )


class ContentGapRefreshView(APIView):
    """POST runs/s/<slug>/content/gaps/refresh/ → rebuild open gaps from recent prompt results."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        try:
            gaps = content_gaps.refresh_gaps(run)
        except content_gaps.GapError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response({"gaps": [_gap(g) for g in gaps]})


def _owned_gap(run, gap_id):
    return ContentGap.objects.filter(pk=gap_id, organization_id=run.organization_id).first()


class ContentGapDismissView(APIView):
    """POST runs/s/<slug>/content/gaps/<id>/dismiss/ → hide a gap; its prompts stay out of later refreshes."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def post(self, request, slug, gap_id):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        gap = _owned_gap(run, gap_id)
        if gap is None:
            return Response({"detail": "Gap not found."}, status=404)
        if gap.status == ContentGap.Status.OPEN:
            gap.status = ContentGap.Status.DISMISSED
            gap.save(update_fields=["status", "updated_at"])
        return Response(_gap(gap))


class ContentGapDraftView(APIView):
    """POST runs/s/<slug>/content/gaps/<id>/draft/ → write a page for the gap's topic and prompts.

    A gap that already has a draft being written or ready returns it (200).
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, gap_id):
        run, email, err = _brand_run(request, slug, write=True)
        if err:
            return err
        gap = _owned_gap(run, gap_id)
        if gap is None:
            return Response({"detail": "Gap not found."}, status=404)
        if gap.draft and gap.draft.status != ContentDraft.Status.FAILED:
            return Response(_detail(gap.draft), status=200)
        draft = ContentDraft.objects.create(
            organization_id=run.organization_id,
            analysis_run=run,
            topic=gap.topic,
            prompts=content_drafts.prompt_list(gap.prompts)[: content_drafts.MAX_DRAFT_PROMPTS],
            created_by=email,
        )
        gap.draft = draft
        gap.status = ContentGap.Status.DRAFTED
        gap.save(update_fields=["draft", "status", "updated_at"])
        content_drafts.start_generation(draft.id)
        return Response(_detail(draft), status=status.HTTP_202_ACCEPTED)


KEYWORD_MAX = 200
UNSCHEDULED_MAX = 30
PROMPT_MAX = 300


class ContentCalendarView(APIView):
    """GET  runs/s/<slug>/content/calendar/?start=YYYY-MM-DD → the 7 days from ``start`` (default: this Monday).
    POST runs/s/<slug>/content/calendar/ {keyword, scheduled_for} → plan a page for that day.
    """

    permission_classes = [AllowAny]

    def get_throttles(self):
        return [ExpensiveThrottle()] if self.request.method == "POST" else [PollingThrottle()]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        today = timezone.localdate()
        try:
            start = date.fromisoformat(request.query_params.get("start") or "")
        except ValueError:
            start = today - timedelta(days=today.weekday())
        try:
            days = int(request.query_params.get("days") or 7)
        except ValueError:
            days = 7
        days = max(1, min(days, content_calendar.MAX_RANGE_DAYS))
        entries = content_calendar.week_entries(run.organization_id, start, days)
        sow_ids = sow_action_ids(run)
        drafts = ContentDraft.objects.filter(organization_id=run.organization_id)
        return Response(
            {
                "start": start.isoformat(),
                "days": days,
                "today": today.isoformat(),
                "entries": [_summary(d, sow_ids) for d in entries],
                # Planned pages taken off the calendar: waiting for a day.
                "unscheduled": [
                    _summary(d, sow_ids)
                    for d in drafts.filter(
                        status=ContentDraft.Status.QUEUED, scheduled_for__isnull=True
                    ).order_by("-updated_at")[:UNSCHEDULED_MAX]
                ],
                "published": drafts.filter(status=ContentDraft.Status.PUBLISHED).count(),
                "queued": drafts.filter(status=ContentDraft.Status.QUEUED).count(),
            }
        )

    def post(self, request, slug):
        run, email, err = _brand_run(request, slug, write=True)
        if err:
            return err
        prompt = " ".join(str(request.data.get("prompt") or "").split())
        keyword = " ".join(str(request.data.get("keyword") or "").split())
        if prompt and len(prompt) > PROMPT_MAX:
            return Response({"detail": f"Keep the prompt under {PROMPT_MAX} characters."}, status=400)
        if not prompt and (not keyword or len(keyword) > KEYWORD_MAX):
            return Response(
                {"detail": "Give the prompt (the question buyers ask) for this page."}, status=400
            )
        day, bad = _parse_day(request.data.get("scheduled_for"))
        if bad:
            return bad
        gap = None
        if request.data.get("gap_id") is not None:
            gap = ContentGap.objects.filter(
                pk=request.data.get("gap_id"),
                organization_id=run.organization_id,
                status=ContentGap.Status.OPEN,
            ).first()
            if gap is None:
                return Response({"detail": "That idea is already planned or was removed."}, status=409)
        draft = content_calendar.add_entry(run, day, email, prompt=prompt, keyword=keyword)
        if gap is not None:
            # The idea now has a page: it leaves "Ideas to schedule" (and comes back if the page is deleted).
            gap.status, gap.draft = ContentGap.Status.DRAFTED, draft
            gap.save(update_fields=["status", "draft", "updated_at"])
        return Response(_detail(draft), status=status.HTTP_201_CREATED)


class ContentDraftWriteView(APIView):
    """POST runs/s/<slug>/content/drafts/<id>/write/ → write a queued (or failed) entry now.

    {rewrite: true} also rewrites a finished draft in the current page format (replaces edits).
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, draft_id):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        draft = ContentDraft.objects.filter(pk=draft_id, organization_id=run.organization_id).first()
        if draft is None:
            return Response({"detail": "Draft not found."}, status=404)
        rewritable = (ContentDraft.Status.READY, ContentDraft.Status.PUBLISHED)
        allowed = draft.status in (ContentDraft.Status.QUEUED, ContentDraft.Status.FAILED) or (
            bool(request.data.get("rewrite")) and draft.status in rewritable
        )
        if not allowed:
            return Response({"detail": "This page is already written or being written."}, status=409)
        content_calendar.start_writing(draft)
        return Response(_detail(draft), status=status.HTTP_202_ACCEPTED)


class ContentDraftPublishView(APIView):
    """POST runs/s/<slug>/content/drafts/<id>/publish/ {url?} → mark a finished page as live."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def post(self, request, slug, draft_id):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        draft = ContentDraft.objects.filter(pk=draft_id, organization_id=run.organization_id).first()
        if draft is None:
            return Response({"detail": "Draft not found."}, status=404)
        if draft.status not in (ContentDraft.Status.READY, ContentDraft.Status.PUBLISHED):
            return Response({"detail": "Only a finished draft can be marked published."}, status=409)
        url = str(request.data.get("url") or "").strip()
        if url and not page_enhancer.is_brand_page(run, url):
            return Response({"detail": "The live address should be on this brand's own site."}, status=400)
        draft.status = ContentDraft.Status.PUBLISHED
        draft.published_url = url[:500]
        draft.published_at = timezone.now()
        draft.save(update_fields=["status", "published_url", "published_at", "updated_at"])
        return Response(_detail(draft))


class ContentDraftWordPressView(APIView):
    """POST runs/s/<slug>/content/drafts/<id>/wordpress/ → send a finished page to the brand's WordPress as a draft."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, draft_id):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        draft = ContentDraft.objects.filter(pk=draft_id, organization_id=run.organization_id).first()
        if draft is None:
            return Response({"detail": "Draft not found."}, status=404)
        try:
            content_publish.push_to_wordpress(draft)
        except content_publish.PushError as exc:
            return Response({"detail": str(exc)}, status=exc.status)
        return Response(_detail(draft))


class ContentWireframeView(APIView):
    """POST runs/s/<slug>/content/wireframe/ (multipart: file=.xlsx) -> the workbook back, rewritten in place.

    Owners and agency admins only (it costs an LLM call). Only text cells in the Copy column
    change; layout, styles, merged cells and other sheets are kept.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]
    parser_classes = [MultiPartParser]

    def post(self, request, slug):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        upload = request.FILES.get("file")
        if upload is None or not upload.name.lower().endswith(".xlsx"):
            return Response({"detail": "Upload an Excel file (.xlsx)."}, status=400)
        if upload.size > WIREFRAME_MAX_BYTES:
            return Response({"detail": "Keep the wireframe under 2 MB."}, status=413)
        try:
            data = wireframe_enhance.enhance_wireframe(run, upload.read())
        except (wireframe_sheet.WireframeError, page_enhancer.PageEnhancerError) as exc:
            return Response({"detail": str(exc)}, status=400)
        stem = get_valid_filename(upload.name.rsplit(".", 1)[0]) or "wireframe"
        response = HttpResponse(data, content_type=XLSX_TYPE)
        response["Content-Disposition"] = f'attachment; filename="{stem}-enhanced.xlsx"'
        return response
