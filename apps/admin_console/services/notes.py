"""Staff notes on customer accounts. Append-only: an edit adds a new note that
replaces the old one; the old one stays in history."""

from __future__ import annotations

from django.db import IntegrityError, transaction

from shared.exceptions import NotFoundError, ValidationError

from ..models import StaffNote
from . import audit

MAX_LENGTH = 4000


def _clean(body: str) -> str:
    body = (body or "").strip()
    if not body:
        raise ValidationError("Write something first.")
    if len(body) > MAX_LENGTH:
        raise ValidationError(f"Notes are limited to {MAX_LENGTH} characters.")
    return body


def current_notes(email: str) -> list[dict]:
    """Newest first, each with how many earlier versions it has."""
    notes = list(StaffNote.objects.filter(email=email.lower()).order_by("-created_at"))
    replaced = {n.replaces_id for n in notes if n.replaces_id}
    by_id = {n.id: n for n in notes}
    out = []
    for n in notes:
        if n.id in replaced:
            continue
        versions, prev = [], by_id.get(n.replaces_id)
        while prev is not None:
            versions.append(
                {"body": prev.body, "author_email": prev.author_email, "created_at": prev.created_at}
            )
            prev = by_id.get(prev.replaces_id)
        out.append(
            {
                "id": n.id,
                "body": n.body,
                "author_email": n.author_email,
                "created_at": n.created_at,
                "edited": bool(versions),
                "earlier_versions": versions,
            }
        )
    return out


def add_note(
    email: str, body: str, *, actor_email: str, replaces_id: int | None = None, request=None
) -> dict:
    body = _clean(body)
    email = email.lower()
    replaces = None
    if replaces_id is not None:
        replaces = StaffNote.objects.filter(pk=replaces_id, email=email).first()
        if replaces is None:
            raise NotFoundError("No such note on this account.")
        if StaffNote.objects.filter(replaces=replaces).exists():
            raise ValidationError("That note was already edited. Reload to see the latest version.")
    try:
        with transaction.atomic():
            note = StaffNote.objects.create(
                email=email, body=body, author_email=actor_email, replaces=replaces
            )
    except IntegrityError as exc:  # two staff editing the same note at once
        raise ValidationError("That note was already edited. Reload to see the latest version.") from exc
    audit.record(
        actor_email=actor_email,
        action="note_added",
        target=email,
        detail={"note": note.id, "replaces": replaces_id, "length": len(body)},
        request=request,
    )
    return {"id": note.id}
