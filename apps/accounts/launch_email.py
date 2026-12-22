"""The "signalor.ai is live" announcement to enterprise leads.

Sent from hello@signalor.ai for this campaign only: the site-wide default sender
(``settings.DEFAULT_FROM_EMAIL``) is not touched. The command in
``management/commands/send_launch_email.py`` does the sending; this module holds
the copy, the links and the recipient rules, so they can be tested without a send.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

FROM_EMAIL = "Signalor <hello@signalor.ai>"
SUBJECT = "ChatGPT is gossiping about your brand (signalor.ai is live)"

SIGN_UP_URL = "https://signalor.ai/sign-up"
SIGN_IN_URL = "https://signalor.ai/sign-in"
VIDEO_PAGE_URL = "https://get.signalor.ai"
VIDEO_GIF_URL = "https://signalor.ai/get/signalor-agent.gif"
MARK_URL = "https://signalor.ai/email/signalor-mark.png"

_TEMPLATE_DIR = Path(__file__).parent / "email_templates"
_LINKS = {
    "{{SIGN_UP_URL}}": SIGN_UP_URL,
    "{{SIGN_IN_URL}}": SIGN_IN_URL,
    "{{VIDEO_PAGE_URL}}": VIDEO_PAGE_URL,
    "{{VIDEO_GIF_URL}}": VIDEO_GIF_URL,
    "{{MARK_URL}}": MARK_URL,
}
_EMAIL_HEADER = "email"


def render() -> tuple[str, str]:
    """The announcement as ``(html, plain text)``."""
    return _fill("launch_announcement.html"), _fill("launch_announcement.txt")


def _fill(name: str) -> str:
    text = (_TEMPLATE_DIR / name).read_text(encoding="utf-8")
    for token, value in _LINKS.items():
        text = text.replace(token, value)
    return text


@dataclass
class RecipientPlan:
    valid: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    suppressed: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)


def plan_recipients(addresses: list[str], suppressed: list[str] | None = None) -> RecipientPlan:
    """Sort addresses into who gets the email and who is set aside, and why."""
    blocked = {a.strip().lower() for a in suppressed or [] if a.strip()}
    plan = RecipientPlan()
    seen: set[str] = set()
    for raw in addresses:
        address = raw.strip().lower()
        if not address:
            continue
        if not _is_valid(address):
            plan.invalid.append(address)
        elif address in seen:
            plan.duplicates.append(address)
        elif address in blocked:
            plan.suppressed.append(address)
        else:
            plan.valid.append(address)
        seen.add(address)
    return plan


def _is_valid(address: str) -> bool:
    try:
        validate_email(address)
    except ValidationError:
        return False
    return True


def read_emails(path: Path) -> list[str]:
    """Addresses from a CSV: the ``email`` column if there is a header, else the first column."""
    with path.open(newline="", encoding="utf-8-sig") as handle:
        rows = [row for row in csv.reader(handle) if row]
    if not rows:
        return []
    header = [cell.strip().lower() for cell in rows[0]]
    if _EMAIL_HEADER in header:
        column = header.index(_EMAIL_HEADER)
        return [row[column] for row in rows[1:] if len(row) > column]
    return [row[0] for row in rows]
