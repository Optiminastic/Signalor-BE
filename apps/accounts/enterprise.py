"""Enterprise 'Contact Sales' lead capture.

POST /api/enterprise/lead/ — public (AllowAny), throttled per IP, spam-filtered
(see lead_checks). Persists the lead to
the EnterpriseLead table (nothing gets lost) AND best-effort emails the sales
inbox so the team is notified immediately. Email failure never fails the request
— the row is already saved.

All fields are untrusted client claims; the serializer validates shape and the
server stamps created_at / status.
"""

from __future__ import annotations

import logging
import os

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import EmailMessage
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import AuthSendThrottle, LeadFormThrottle

from .lead_checks import (
    count_links,
    has_letter,
    is_bot_submission,
    is_disposable_email,
    is_recent_duplicate,
    looks_like_spam_text,
    normalize_website,
)
from .models import EnterpriseLead

logger = logging.getLogger("apps")


def _sales_inbox() -> str:
    return (
        os.getenv("ENTERPRISE_SALES_EMAIL", "").strip()
        or getattr(settings, "DEFAULT_FROM_EMAIL", None)
        or "hello@signalor.ai"
    )


def _default_from() -> str:
    return getattr(settings, "DEFAULT_FROM_EMAIL", None) or "Signalor <billing@signalor.ai>"


CURRENCIES = ("GBP", "USD", "EUR", "INR")
AI_ENGINES = ("chatgpt", "gemini", "perplexity", "claude", "google", "bing")
TEAM_SIZES = ("1-10", "11-50", "51-200", "201-1000", "1000+")
MAX_PROMPTS = 100_000
MAX_BRANDS = 10_000
MAX_INVESTMENT_LINKS = 1


class EnterpriseLeadSerializer(serializers.ModelSerializer):
    """Request schema. Every field is an untrusted claim; reject what a person
    filling in the form could not have typed."""

    brand_name = serializers.CharField(min_length=2, max_length=100, trim_whitespace=True)
    website = serializers.CharField(max_length=255, trim_whitespace=True)
    email = serializers.EmailField(max_length=254, error_messages={"invalid": "Enter a valid work email."})
    prompts_required = serializers.IntegerField(
        min_value=1, max_value=MAX_PROMPTS, required=False, allow_null=True
    )
    brands_count = serializers.IntegerField(
        min_value=1, max_value=MAX_BRANDS, required=False, allow_null=True
    )
    current_investment = serializers.CharField(
        max_length=1000, required=False, allow_blank=True, trim_whitespace=True, default=""
    )
    support_level = serializers.ChoiceField(
        choices=EnterpriseLead.SupportLevel.choices, required=False, allow_blank=True, default=""
    )
    preferred_currency = serializers.ChoiceField(
        choices=CURRENCIES, required=False, allow_blank=True, default=""
    )
    team_size = serializers.ChoiceField(choices=TEAM_SIZES, required=False, allow_blank=True, default="")
    ai_engines = serializers.ListField(
        child=serializers.ChoiceField(choices=AI_ENGINES),
        required=False,
        default=list,
        max_length=len(AI_ENGINES),
    )

    class Meta:
        model = EnterpriseLead
        fields = [
            "brand_name",
            "website",
            "email",
            "prompts_required",
            "brands_count",
            "current_investment",
            "support_level",
            "preferred_currency",
            "team_size",
            "ai_engines",
        ]

    def validate_brand_name(self, value: str) -> str:
        if looks_like_spam_text(value) or not has_letter(value):
            raise serializers.ValidationError("Enter your brand or company name.")
        return value

    def validate_website(self, value: str) -> str:
        try:
            return normalize_website(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError("Enter a valid website, e.g. acme.com.") from exc

    def validate_email(self, value: str) -> str:
        email = value.strip().lower()
        if is_disposable_email(email):
            raise serializers.ValidationError("Use your work email address.")
        return email

    def validate_current_investment(self, value: str) -> str:
        if count_links(value) > MAX_INVESTMENT_LINKS or "<" in value:
            raise serializers.ValidationError("Describe your current investment without links.")
        return value

    def validate_ai_engines(self, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


def _notify_sales(lead: EnterpriseLead) -> None:
    """Best-effort notification email to the sales inbox."""
    lines = [
        f"Brand: {lead.brand_name}",
        f"Website: {lead.website or '—'}",
        f"Contact email: {lead.email or '—'}",
        f"Prompts required: {lead.prompts_required if lead.prompts_required is not None else '—'}",
        f"Brands / domains: {lead.brands_count if lead.brands_count is not None else '—'}",
        f"Current SEO/content investment: {lead.current_investment or '—'}",
        f"Required support level: {lead.support_level or '—'}",
        f"Preferred currency: {lead.preferred_currency or '—'}",
        f"Team size: {lead.team_size or '—'}",
        f"AI engines to track: {', '.join(lead.ai_engines) if lead.ai_engines else '—'}",
        "",
        f"Submitted: {lead.created_at:%Y-%m-%d %H:%M UTC}",
    ]
    try:
        EmailMessage(
            subject=f"[Enterprise lead] {lead.brand_name}",
            body="\n".join(lines),
            from_email=_default_from(),
            to=[_sales_inbox()],
            reply_to=[lead.email] if lead.email else None,
        ).send(fail_silently=True)
    except Exception:
        logger.exception("enterprise: failed to send sales notification for lead id=%s", lead.id)


class EnterpriseLeadCreateView(APIView):
    """POST /api/enterprise/lead/ — capture an Enterprise 'Contact Sales' lead.

    Bots (honeypot filled, submitted too fast) and repeat submissions from the
    same email within a day get the normal success response, but nothing is
    saved or emailed, so a spammer cannot tell the difference.
    """

    permission_classes = [AllowAny]
    throttle_classes = [AuthSendThrottle, LeadFormThrottle]

    def post(self, request):
        if is_bot_submission(request.data):
            logger.info("enterprise: dropped bot submission")
            return _accepted(lead_id=0)
        serializer = EnterpriseLeadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if is_recent_duplicate(EnterpriseLead, serializer.validated_data["email"]):
            logger.info("enterprise: dropped duplicate submission")
            return _accepted(lead_id=0)
        lead = serializer.save()
        _notify_sales(lead)
        return _accepted(lead_id=lead.id)


def _accepted(lead_id: int) -> Response:
    return Response({"ok": True, "id": lead_id}, status=status.HTTP_201_CREATED)
