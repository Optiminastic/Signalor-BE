"""
Agent memory: short notes the Growth Agent keeps about a brand between chats.

Kept out of ``models.py`` (already large); registered from there so Django finds
it. See ``docs/implementation/PHASE_3_DASHBOARD_CONTEXT.md``.

A memory is something the owner said that should hold from now on ("never
mention competitor X", "we only sell in the UK"). Each is filed under the part of
the brand it is about, so the brain can show what the agent has learned about the
brand's voice, audience and so on. The owner can see every memory and delete any
of them. A reason the owner gives when rejecting a draft becomes a *suggested*
memory: it reaches the agent only after the owner accepts it. Memories guide the agent's wording and choices; they are
never a permission and cannot change approvals, budgets or safety checks.
"""

from __future__ import annotations

from django.db import models

MEMORY_TEXT_CHARS = 300


class AgentMemory(models.Model):
    class Source(models.TextChoices):
        CHAT = "chat", "Saved by the agent from a chat"
        OWNER = "owner", "Added by the owner"
        FEEDBACK = "feedback", "Learned from a draft the owner rejected"

    class Topic(models.TextChoices):
        """The part of the brand a note is about; ``PREFERENCES`` for how the owner likes to work."""

        IDENTITY = "identity", "Identity"
        FACTS = "facts", "Verified facts"
        POSITIONING = "positioning", "Positioning"
        AUDIENCE = "audience", "Audience"
        VOICE = "voice", "Voice"
        COMPETITORS = "competitors", "Competitors"
        PREFERENCES = "preferences", "Preferences"

    class Status(models.TextChoices):
        ACCEPTED = "accepted", "Kept: the agent follows it"
        # Proposed from the owner's own feedback; the agent never sees it until the owner accepts.
        SUGGESTED = "suggested", "Waiting for the owner to accept or dismiss"

    program = models.ForeignKey(
        "growth_agent.GrowthProgram", on_delete=models.CASCADE, related_name="memories"
    )
    text = models.CharField(max_length=MEMORY_TEXT_CHARS)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.CHAT)
    topic = models.CharField(max_length=12, choices=Topic.choices, default=Topic.PREFERENCES)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACCEPTED)
    # Where a suggestion came from, in words for the owner ("You rejected ..."). Never a prompt.
    evidence = models.CharField(max_length=MEMORY_TEXT_CHARS, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["program", "text"], name="growth_memory_unique_text"),
        ]

    def __str__(self) -> str:
        return f"AgentMemory<{self.program_id}:{self.pk}>"
