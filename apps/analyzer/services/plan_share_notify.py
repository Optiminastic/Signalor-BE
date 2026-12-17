"""Tell the client when a Plan deliverable is shared with them.

Two channels, both best-effort: an email to the address the agency gave, and a post in
the brand's connected Slack channel. Sharing itself must never fail because one is down.
"""

from __future__ import annotations

import logging
import os

from django.core.mail import send_mail
from django.core.validators import validate_email

from apps.integrations.services.slack import notify as slack_notify

logger = logging.getLogger("apps")


def plan_url(org_slug: str) -> str:
    base = os.getenv("FRONTEND_URL", "https://signalor.ai").rstrip("/")
    return f"{base}/dashboard/{org_slug}/plan" if org_slug else base


def _email_body(brand: str, title: str, client_part: str, url: str) -> str:
    lines = [f"A new deliverable is ready for {brand}:", "", title]
    if client_part.strip():
        lines += ["", f"What we need from you: {client_part.strip()}"]
    lines += ["", f"Open the plan: {url}"]
    return "\n".join(lines)


def _send_email(to: str, brand: str, title: str, client_part: str, url: str) -> bool:
    try:
        send_mail(
            subject=f"{brand}: {title} is ready for you",
            message=_email_body(brand, title, client_part, url),
            from_email=None,
            recipient_list=[to],
        )
        return True
    except Exception:
        logger.exception("plan share: email to %s failed", to)
        return False


def clean_email(value: object) -> str | None:
    """The address to notify: "" when none was given, None when it is not a valid address."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        validate_email(text)
    except Exception:
        return None
    return text


def notify_shared(deliverable, client_email: str = "") -> dict:
    """Email and Slack the client about a newly shared deliverable. Returns what was sent."""
    org = deliverable.organization
    url = plan_url(org.slug or "")
    brand = org.name or "your brand"
    emailed = bool(client_email) and _send_email(
        client_email, brand, deliverable.title, deliverable.client_responsibility, url
    )
    slacked = slack_notify.notify_deliverable_shared(
        org.pk,
        brand=brand,
        title=deliverable.title,
        client_part=deliverable.client_responsibility,
        plan_url=url,
    )
    return {"emailed": emailed, "slacked": slacked}
