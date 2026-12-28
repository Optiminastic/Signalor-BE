"""The report emails a customer can turn off, and when each was last sent."""

from __future__ import annotations

from django.utils import timezone

from .models import EmailPreference

WEEKLY_REPORT = "weekly_report"
ANALYSIS_FINISHED = "analysis_finished"
KINDS = (WEEKLY_REPORT, ANALYSIS_FINISHED)


def _norm(email: str | None) -> str:
    return (email or "").strip().lower()


def _row(email: str) -> EmailPreference:
    return EmailPreference.objects.filter(email=_norm(email)).first() or EmailPreference(email=_norm(email))


def wants(email: str | None, kind: str) -> bool:
    """Whether to send this email. On unless the customer turned it off."""
    return bool(getattr(_row(email or ""), kind))


def record_sent(email: str | None, kind: str) -> None:
    if _norm(email):
        EmailPreference.objects.update_or_create(
            email=_norm(email), defaults={f"{kind}_sent_at": timezone.now()}
        )


def set_choices(email: str, choices: dict[str, bool]) -> None:
    EmailPreference.objects.update_or_create(email=_norm(email), defaults=choices)


def payload(email: str) -> list[dict]:
    row = _row(email)
    return [
        {"kind": kind, "enabled": getattr(row, kind), "last_sent_at": getattr(row, f"{kind}_sent_at")}
        for kind in KINDS
    ]
