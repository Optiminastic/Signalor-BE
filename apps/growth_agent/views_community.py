"""Social pages: where the brand's category is discussed on Reddit and on Quora.

GET   programs/<slug>/community/<platform>/                 the Social page
GET   programs/<slug>/community/topic/                      topic words
POST  programs/<slug>/community/topic/                      {"words"?: [...], "facts"?: "..."}
GET   programs/<slug>/community/<platform>/replies/         reply actions (tops up the week's picks)
POST  programs/<slug>/community/<platform>/replies/         {"key", "variant", "angle"?} -> write a draft
PATCH programs/<slug>/community/<platform>/replies/<id>/    {"edited_text"?, "status"?}

Owner-only: the brand is looked up among the signed-in user's own brands, so it works
without Agent mode. Replies: Reddit and Quora. Signalor never posts; the owner
copies the draft, posts it themselves and marks it posted.
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response

from .models import CommunityReply
from .services import programs
from .services.community import replies, report, threads, topic
from .services.outreach.allowance import allowance, limit_message
from .views import GrowthBaseView

NOT_FOUND = {"detail": "Brand not found."}
MAX_EDIT_CHARS = 5000
MAX_ANGLE_CHARS = 300


def _brand(request, org_slug: str):
    """(organization, program or None), or (None, 404 response)."""
    email = request.user.email
    organization = programs.get_managed_organization(email, org_slug)
    if organization is None:
        return None, Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
    return organization, programs.get_program(email, org_slug)


def _bad(detail: str) -> Response:
    return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)


def _topic_body(organization) -> dict:
    return {"words": topic.words_for(organization), "facts": topic.facts_for(organization)}


def _unknown(what: str) -> Response:
    return Response({"detail": f"Unknown {what}."}, status=status.HTTP_404_NOT_FOUND)


class CommunityView(GrowthBaseView):
    def get(self, request, org_slug: str, platform: str):
        if platform not in threads.PLATFORMS:
            return _unknown("platform")
        organization, program = _brand(request, org_slug)
        if organization is None:
            return program
        return Response(report.report(organization, platform, program))


class CommunityTopicView(GrowthBaseView):
    def get(self, request, org_slug: str):
        organization, missing = _brand(request, org_slug)
        if organization is None:
            return missing
        return Response(_topic_body(organization))

    def post(self, request, org_slug: str):
        organization, missing = _brand(request, org_slug)
        if organization is None:
            return missing
        words, facts = request.data.get("words"), request.data.get("facts")
        if words is None and facts is None:
            return _bad("Send words and/or facts.")
        if words is not None and (not isinstance(words, list) or not all(isinstance(w, str) for w in words)):
            return _bad("words must be a list of strings.")
        if facts is not None and (not isinstance(facts, str) or len(facts) > topic.MAX_FACTS_CHARS):
            return _bad(f"facts must be text, at most {topic.MAX_FACTS_CHARS} characters.")
        if words is not None:
            topic.save(organization, words, request.user.email)
        if facts is not None:
            topic.save_facts(organization, facts, request.user.email)
        return Response(_topic_body(organization))


class CommunityRepliesView(GrowthBaseView):
    def get(self, request, org_slug: str, platform: str):
        if platform not in replies.PLATFORMS:
            return _unknown("platform")
        organization, program = _brand(request, org_slug)
        if organization is None:
            return program
        found = replies.actions(organization, platform, program)
        return Response(
            {
                "replies": [replies.serialize(r) for r in found],
                "drafts_today": replies.drafts_today(organization),
                "daily_draft_limit": replies.DAILY_DRAFTS,
                "weekly_picks": replies.WEEKLY_PICKS,
                "monthly_allowance": allowance(organization).as_dict(),
            }
        )

    def post(self, request, org_slug: str, platform: str):
        if platform not in replies.PLATFORMS:
            return _unknown("platform")
        organization, program = _brand(request, org_slug)
        if organization is None:
            return program
        variant = request.data.get("variant", CommunityReply.Variant.HELP)
        if variant not in CommunityReply.Variant.values:
            return Response({"detail": "Unknown variant."}, status=status.HTTP_400_BAD_REQUEST)
        angle = request.data.get("angle", "")
        if not isinstance(angle, str) or len(angle) > MAX_ANGLE_CHARS:
            return _bad(f"angle must be text, at most {MAX_ANGLE_CHARS} characters.")
        reply = replies.for_thread(organization, platform, str(request.data.get("key", "")), program)
        if reply is None:
            return _unknown("thread")
        try:
            reply = replies.draft(reply, variant, request.user.email, angle)
        except replies.MonthlyAllowanceUsed:
            detail = limit_message(allowance(organization))
            return Response(
                {"detail": detail, "code": "monthly_allowance"}, status=status.HTTP_429_TOO_MANY_REQUESTS
            )
        except replies.DraftLimitReached:
            detail = f"Daily limit reached ({replies.DAILY_DRAFTS} suggested replies). Try again tomorrow."
            return Response(
                {"detail": detail, "code": "draft_limit"}, status=status.HTTP_429_TOO_MANY_REQUESTS
            )
        except replies.DraftFailed:
            detail = "Couldn't write a reply right now. Try again in a minute."
            return Response(
                {"detail": detail, "code": "draft_failed"}, status=status.HTTP_503_SERVICE_UNAVAILABLE
            )
        return Response(replies.serialize(reply))


class CommunityReplyView(GrowthBaseView):
    def patch(self, request, org_slug: str, platform: str, reply_id: int):
        if platform not in replies.PLATFORMS:
            return _unknown("platform")
        organization, missing = _brand(request, org_slug)
        if organization is None:
            return missing
        reply = CommunityReply.objects.filter(
            organization=organization, platform=platform, pk=reply_id
        ).first()
        if reply is None:
            return _unknown("reply")
        edited = request.data.get("edited_text")
        new_status = request.data.get("status")
        if edited is not None and (not isinstance(edited, str) or len(edited) > MAX_EDIT_CHARS):
            return Response({"detail": "Reply text is too long."}, status=status.HTTP_400_BAD_REQUEST)
        if new_status is not None and new_status not in CommunityReply.Status.values:
            return Response({"detail": "Unknown status."}, status=status.HTTP_400_BAD_REQUEST)
        return Response(replies.serialize(replies.update(reply, edited_text=edited, status=new_status)))
