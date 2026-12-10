"""Changing a lead's status from the console. Audited by the calling view."""

from __future__ import annotations

from shared.exceptions import NotFoundError, ValidationError

from ..selectors.leads import KINDS, ROW


def set_status(kind: str, lead_id: int, status: str) -> tuple[dict, str]:
    """Set the lead's status; returns the lead and its previous status."""
    model = KINDS.get(kind)
    if model is None:
        raise NotFoundError("Unknown lead form.")
    if status not in model.Status.values:
        raise ValidationError(f"status must be one of {', '.join(model.Status.values)}.")
    lead = model.objects.filter(pk=lead_id).first()
    if lead is None:
        raise NotFoundError("No such lead.")
    previous = lead.status
    if previous != status:
        lead.status = status
        lead.save(update_fields=["status", "updated_at"])
    return ROW[kind](lead), previous
