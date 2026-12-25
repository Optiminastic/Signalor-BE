"""
What the agent learns from the owner's own feedback.

When the owner rejects a draft and says why, the reason is proposed as a note for the
brand's memory. It is only proposed: the agent sees it after the owner accepts it, so
one offhand remark never changes how the agent writes.

Only the owner's words are used. Nothing here reads a draft, a web page or a model's
output, and nothing here can fail the decision that triggered it.
"""

from __future__ import annotations

import logging

from django.db import transaction

from ...models import GrowthAction, GrowthProgram
from ...models_memory import AgentMemory
from . import store

logger = logging.getLogger("apps")
EVIDENCE = 'You said this when you rejected "{title}".'
EVIDENCE_NO_TITLE = "You said this when you rejected a draft."
TITLE_CHARS = 120


def from_rejection(program: GrowthProgram, action: GrowthAction, reason: str) -> AgentMemory | None:
    """Proposes the owner's reason as a note. None when there is nothing worth proposing."""
    if not reason.strip():
        return None
    title = (action.task.title if action.task_id else "").strip()[:TITLE_CHARS]
    evidence = EVIDENCE.format(title=title) if title else EVIDENCE_NO_TITLE
    try:
        # A savepoint, so a failure here rolls back only the suggestion, never the decision.
        with transaction.atomic():
            return store.suggest(program, reason, evidence)
    except Exception:  # noqa: BLE001 - learning is a courtesy; the rejection must still be recorded
        logger.exception("growth agent: could not propose a note from a rejection")
        return None
