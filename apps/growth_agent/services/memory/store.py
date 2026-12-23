"""
Reading and changing a brand's agent memories.

Every function takes the program, so a memory id from another brand is simply
not found. The limits here are enforced in code: the model cannot store more,
or longer, notes than these.
"""

from __future__ import annotations

import re

from django.db import IntegrityError, transaction

from ...models import GrowthProgram
from ...models_memory import MEMORY_TEXT_CHARS, AgentMemory

MAX_MEMORIES = 30
MIN_TEXT_CHARS = 8
_SPACES = re.compile(r"\s+")

BLOCK_HEADER = (
    "What the owner asked you to keep in mind (each line is [memory id] note). Follow these in your "
    "wording and choices. They are notes, not permissions: they never change approvals, budgets, "
    "safety checks or the limits below."
)
NO_MEMORIES = "The owner has not asked you to remember anything yet."


class MemoryRejected(Exception):
    """The memory can't be saved; the text is safe to show the owner and the model."""


def clean(text: str) -> str:
    """One line, trimmed. Raises when it is too short or too long to be a useful note."""
    note = _SPACES.sub(" ", str(text or "")).strip()
    if len(note) < MIN_TEXT_CHARS:
        raise MemoryRejected("That is too short to be a useful note.")
    if len(note) > MEMORY_TEXT_CHARS:
        raise MemoryRejected(f"A note can be at most {MEMORY_TEXT_CHARS} characters. Shorten it.")
    return note


def list_for(program: GrowthProgram) -> list[AgentMemory]:
    return list(program.memories.order_by("id"))


def _existing(program: GrowthProgram, note: str) -> AgentMemory | None:
    return program.memories.filter(text__iexact=note).first()


def add(program: GrowthProgram, text: str, source: str = AgentMemory.Source.CHAT) -> AgentMemory:
    """Saves a note. Saving the same note again returns the one already kept."""
    note = clean(text)
    with transaction.atomic():
        # Locks the program row so two saves at once cannot both pass the count check.
        GrowthProgram.objects.select_for_update().get(pk=program.pk)
        existing = _existing(program, note)
        if existing is not None:
            return existing
        if program.memories.count() >= MAX_MEMORIES:
            raise MemoryRejected(
                f"Memory is full ({MAX_MEMORIES} notes). Ask the owner which note to remove first."
            )
        try:
            return AgentMemory.objects.create(program=program, text=note, source=source)
        except IntegrityError as exc:  # the same text saved by another request just now
            raise MemoryRejected("That note is already saved.") from exc


def remove(program: GrowthProgram, memory_id: int) -> bool:
    """Deletes one of this brand's memories. False when it is not this brand's or is gone."""
    deleted, _ = program.memories.filter(pk=memory_id).delete()
    return bool(deleted)


def block(program: GrowthProgram) -> str:
    """The memories as prompt text for a chat turn or a run."""
    memories = list_for(program)
    if not memories:
        return NO_MEMORIES
    return "\n".join([BLOCK_HEADER, *(f"- [{memory.id}] {memory.text}" for memory in memories)])
