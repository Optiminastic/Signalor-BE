"""
Agent memory: short notes the Growth Agent keeps about a brand between chats.

Kept out of ``models.py`` (already large); registered from there so Django finds
it. See ``docs/implementation/PHASE_3_DASHBOARD_CONTEXT.md``.

A memory is something the owner said that should hold from now on ("never
mention competitor X", "we only sell in the UK"). The owner can see every memory
and delete any of them. Memories guide the agent's wording and choices; they are
never a permission and cannot change approvals, budgets or safety checks.
"""

from __future__ import annotations

from django.db import models

MEMORY_TEXT_CHARS = 300


class AgentMemory(models.Model):
    class Source(models.TextChoices):
        CHAT = "chat", "Saved by the agent from a chat"
        OWNER = "owner", "Added by the owner"

    program = models.ForeignKey(
        "growth_agent.GrowthProgram", on_delete=models.CASCADE, related_name="memories"
    )
    text = models.CharField(max_length=MEMORY_TEXT_CHARS)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.CHAT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["program", "text"], name="growth_memory_unique_text"),
        ]

    def __str__(self) -> str:
        return f"AgentMemory<{self.program_id}:{self.pk}>"
