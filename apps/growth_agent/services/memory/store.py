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
MAX_SUGGESTIONS = 10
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


def _accepted(program: GrowthProgram):
    return program.memories.filter(status=AgentMemory.Status.ACCEPTED)


def list_for(program: GrowthProgram) -> list[AgentMemory]:
    """The notes the agent follows. Suggestions are never among them."""
    return list(_accepted(program).order_by("id"))


def suggestions(program: GrowthProgram) -> list[AgentMemory]:
    """Notes proposed from the owner's feedback, waiting for the owner; newest first."""
    return list(program.memories.filter(status=AgentMemory.Status.SUGGESTED).order_by("-id"))


def _existing(program: GrowthProgram, note: str) -> AgentMemory | None:
    return program.memories.filter(text__iexact=note).first()


def _check_room(program: GrowthProgram) -> None:
    if _accepted(program).count() >= MAX_MEMORIES:
        raise MemoryRejected(
            f"Memory is full ({MAX_MEMORIES} notes). Ask the owner which note to remove first."
        )


def _lock(program: GrowthProgram) -> None:
    """Locks the program row so two saves at once cannot both pass a count check."""
    GrowthProgram.objects.select_for_update().get(pk=program.pk)


def _keep(program: GrowthProgram, memory: AgentMemory) -> AgentMemory:
    """Turns a suggestion into a note the agent follows; a kept note is returned as it is."""
    if memory.status == AgentMemory.Status.ACCEPTED:
        return memory
    _check_room(program)
    memory.status = AgentMemory.Status.ACCEPTED
    memory.save(update_fields=["status", "updated_at"])
    return memory


def add(
    program: GrowthProgram,
    text: str,
    source: str = AgentMemory.Source.CHAT,
    topic: str = AgentMemory.Topic.PREFERENCES,
) -> AgentMemory:
    """Saves a note. Saving the same note again returns the one already kept."""
    note = clean(text)
    with transaction.atomic():
        _lock(program)
        existing = _existing(program, note)
        if existing is not None:
            return _keep(program, existing)
        _check_room(program)
        try:
            return AgentMemory.objects.create(program=program, text=note, source=source, topic=topic)
        except IntegrityError as exc:  # the same text saved by another request just now
            raise MemoryRejected("That note is already saved.") from exc


def suggest(
    program: GrowthProgram,
    text: str,
    evidence: str,
    topic: str = AgentMemory.Topic.PREFERENCES,
) -> AgentMemory | None:
    """Proposes a note from the owner's feedback, for the owner to accept or dismiss.

    Never raises: a suggestion is a courtesy, so a note that is too short, already
    known, or one too many is simply not proposed.
    """
    note = _SPACES.sub(" ", str(text or "")).strip()[:MEMORY_TEXT_CHARS]
    if len(note) < MIN_TEXT_CHARS:
        return None
    with transaction.atomic():
        _lock(program)
        waiting = program.memories.filter(status=AgentMemory.Status.SUGGESTED).count()
        if _existing(program, note) is not None or waiting >= MAX_SUGGESTIONS:
            return None
        return AgentMemory.objects.create(
            program=program,
            text=note,
            topic=topic,
            source=AgentMemory.Source.FEEDBACK,
            status=AgentMemory.Status.SUGGESTED,
            evidence=_SPACES.sub(" ", evidence).strip()[:MEMORY_TEXT_CHARS],
        )


def accept(program: GrowthProgram, memory_id: int) -> AgentMemory | None:
    """Keeps a suggestion, so the agent follows it. None when it is not this brand's."""
    with transaction.atomic():
        _lock(program)
        memory = program.memories.filter(pk=memory_id).first()
        return None if memory is None else _keep(program, memory)


def remove(program: GrowthProgram, memory_id: int) -> bool:
    """Deletes one of this brand's memories. False when it is not this brand's or is gone."""
    deleted, _ = program.memories.filter(pk=memory_id).delete()
    return bool(deleted)


def render(memories: list[AgentMemory]) -> str:
    """Kept notes as prompt text."""
    if not memories:
        return NO_MEMORIES
    return "\n".join([BLOCK_HEADER, *(f"- [{memory.id}] {memory.text}" for memory in memories)])


def block(program: GrowthProgram) -> str:
    """The memories as prompt text for a chat turn or a run."""
    return render(list_for(program))
