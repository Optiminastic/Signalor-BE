"""Public 'Let's get your website growing' lead capture.

POST /api/growth-leads/ — public (AllowAny), throttled per IP. Same spam checks
as the Contact sales form (see lead_checks): bots and same-day repeats get a normal
success reply but nothing is saved or emailed. Persists the
enquiry to the GrowthLead table AND best-effort emails the sales inbox so the
team is notified. Email failure never fails the request — the row is saved.

Mirrors the EnterpriseLead flow in ``enterprise.py``. All fields are untrusted
client claims: the serializer validates and normalises them, and the server
stamps lead_id / created_at / status / services.
"""

from __future__ import annotations

import logging
import uuid

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import EmailMessage
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import AuthSendThrottle, LeadFormThrottle

from .enterprise import _default_from, _sales_inbox
from .lead_checks import (
    count_links,
    has_letter,
    is_bot_submission,
    is_disposable_email,
    is_recent_duplicate,
    looks_like_spam_text,
    normalize_website,
)
from .models import GrowthLead

logger = logging.getLogger("apps")

# Goals may mention a couple of pages; more than that is link spam.
MAX_GOAL_LINKS = 2

ALL_SERVICES = [GrowthLead.Service.SEO, GrowthLead.Service.GEO, GrowthLead.Service.AEO]


def expand_services(service: str) -> list[str]:
    """Map the single dropdown choice to the list of services it covers."""
    if service == GrowthLead.Service.ALL:
        return [str(s) for s in ALL_SERVICES]
    return [service]


class GrowthLeadCreateSerializer(serializers.ModelSerializer):
    """Request schema. Only these six fields are writable by the client."""

    full_name = serializers.CharField(max_length=120, trim_whitespace=True)
    company_name = serializers.CharField(max_length=200, trim_whitespace=True)
    website = serializers.CharField(max_length=500, trim_whitespace=True)
    goals = serializers.CharField(
        max_length=2000, required=False, allow_blank=True, trim_whitespace=True, default=""
    )

    class Meta:
        model = GrowthLead
        fields = ["full_name", "email", "company_name", "website", "service", "goals"]
        extra_kwargs = {
            "email": {"error_messages": {"invalid": "Enter a valid work email."}},
            "service": {"error_messages": {"invalid_choice": "Choose what you'd like to improve."}},
        }

    def validate_full_name(self, value: str) -> str:
        if len(value) < 2 or not has_letter(value) or looks_like_spam_text(value):
            raise serializers.ValidationError("Enter your full name.")
        return value

    def validate_company_name(self, value: str) -> str:
        if not has_letter(value) or looks_like_spam_text(value):
            raise serializers.ValidationError("Enter your company or brand name.")
        return value

    def validate_email(self, value: str) -> str:
        email = value.strip().lower()
        if is_disposable_email(email):
            raise serializers.ValidationError("Use your work email address.")
        return email

    def validate_goals(self, value: str) -> str:
        if count_links(value) > MAX_GOAL_LINKS or "<" in value:
            raise serializers.ValidationError("Include at most 2 links and no HTML.")
        return value

    def validate_website(self, value: str) -> str:
        try:
            return normalize_website(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError("Enter a valid website URL, e.g. acme.com.") from exc

    def create(self, validated_data: dict) -> GrowthLead:
        validated_data["services"] = expand_services(validated_data["service"])
        return super().create(validated_data)


class GrowthLeadResponseSerializer(serializers.ModelSerializer):
    """Response schema — never echo the full row back to an anonymous caller."""

    class Meta:
        model = GrowthLead
        fields = ["lead_id", "status", "created_at"]


def _notify_sales(lead: GrowthLead) -> None:
    """Best-effort notification email to the sales inbox."""
    lines = [
        f"Name: {lead.full_name}",
        f"Email: {lead.email}",
        f"Company / brand: {lead.company_name}",
        f"Website: {lead.website}",
        f"Wants to improve: {lead.get_service_display()}",
        "",
        "Goals:",
        lead.goals or "—",
        "",
        f"Lead ID: {lead.lead_id}",
        f"Submitted: {lead.created_at:%Y-%m-%d %H:%M UTC}",
    ]
    try:
        EmailMessage(
            subject=f"[Growth lead] {lead.company_name}",
            body="\n".join(lines),
            from_email=_default_from(),
            to=[_sales_inbox()],
            reply_to=[lead.email],
        ).send(fail_silently=True)
    except Exception:
        logger.exception("growth_leads: failed to send sales notification for lead=%s", lead.lead_id)


class GrowthLeadCreateView(APIView):
    """POST /api/growth-leads/ — capture a website-growth enquiry."""

    permission_classes = [AllowAny]
    throttle_classes = [AuthSendThrottle, LeadFormThrottle]

    def post(self, request):
        if is_bot_submission(request.data):
            logger.info("growth_leads: dropped bot submission")
            return _quiet_accept()
        serializer = GrowthLeadCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if is_recent_duplicate(GrowthLead, serializer.validated_data["email"]):
            logger.info("growth_leads: dropped duplicate submission")
            return _quiet_accept()
        lead = serializer.save()
        _notify_sales(lead)
        body = GrowthLeadResponseSerializer(lead).data
        return Response({"ok": True, **body}, status=status.HTTP_201_CREATED)


def _quiet_accept() -> Response:
    """The normal success reply for a dropped submission, so a spammer can't tell.

    Nothing is saved or emailed; the website needs a lead id and timestamp to show
    its thank-you state, so fresh ones are made up here.
    """
    from django.utils import timezone

    body = {
        "ok": True,
        "lead_id": str(uuid.uuid4()),
        "status": GrowthLead.Status.NEW,
        "created_at": timezone.now().isoformat(),
    }
    return Response(body, status=status.HTTP_201_CREATED)
