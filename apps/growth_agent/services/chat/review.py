"""
A check on a finished reply, in code, before the owner sees it.

Two things are looked for, both from the turn's own record:
- figures the evidence does not support (``grounding``);
- "I drafted / paused / saved ..." when no tool that changes anything worked
  this turn, and "I sent / approved / published ..." which the chat can never do.

``chat.agent`` sends a reply with problems back to the model once: with ``Review.note()``
to reword it, or, when it claims a change it never made, with ``Review.act_note()`` and its
tools, so it can make the change the owner asked for. What is still wrong after that is shown to the owner as a
note under the reply; a reply is never withheld.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import grounding

# "I've drafted", "I have paused", "I just saved": the agent saying it did something.
_CLAIM = re.compile(
    r"\bI(?:'ve|\u2019ve| have)?\s+(?:just |now |already |also )?"
    r"(drafted|scheduled|paused|resumed|added|created|saved|updated|started|queued|removed|"
    r"skipped|moved|restored|sent|published|posted|approved|connected)\b",
    re.IGNORECASE,
)
# Only the owner can do these, outside the chat, so the agent can never have done them.
NEVER_FROM_CHAT = frozenset({"sent", "published", "posted", "approved", "connected"})
NUMBERS_NOTE = "These figures in your reply are in neither the dashboard snapshot nor a tool result: {numbers}. Remove each one, or replace it with the figure the data actually gives."
NOTHING_CHANGED_NOTE = (
    "Your reply says you {verbs} something, but no tool that changes anything succeeded this turn. "
    "Say what actually happened: nothing was changed, and why if a tool told you."
)
NEVER_NOTE = (
    "Your reply says you {verbs} something. You cannot do that from chat; only the owner can. "
    "Say what is waiting for them instead."
)
REWRITE = (
    "[Automatic check of your last reply, not from the owner]\n{problems}\n"
    "Write the reply again for the owner with only this corrected. Keep everything else, keep the same "
    "language and format, do not mention this check, and do not call any tool."
)
ACT = (
    "[Automatic check of your last reply, not from the owner]\n"
    "Your reply says you {verbs} something, but you called no tool that does it, so nothing has changed. "
    "If the owner asked for exactly that in their last message, call the tool now and then answer. If "
    "they did not, or no tool can do it, answer again and say plainly that nothing was changed. Do not "
    "mention this check, and never say a tool failed unless its result says so."
)


@dataclass(frozen=True)
class Review:
    numbers: list[str] = field(default_factory=list)
    unbacked: list[str] = field(default_factory=list)  # claimed, but nothing was changed
    impossible: list[str] = field(default_factory=list)  # claimed, but never possible from chat

    @property
    def clean(self) -> bool:
        return not (self.numbers or self.unbacked or self.impossible)

    def act_note(self) -> str:
        """What to tell the model when it claimed a change it did not make."""
        return ACT.format(verbs=" / ".join(self.unbacked))

    def note(self) -> str:
        """What to tell the model so it can correct the reply."""
        problems = []
        if self.numbers:
            problems.append(NUMBERS_NOTE.format(numbers=", ".join(self.numbers)))
        if self.unbacked:
            problems.append(NOTHING_CHANGED_NOTE.format(verbs=" / ".join(self.unbacked)))
        if self.impossible:
            problems.append(NEVER_NOTE.format(verbs=" / ".join(self.impossible)))
        return REWRITE.format(problems="\n".join(f"- {p}" for p in problems))


def _claims(reply: str) -> list[str]:
    return sorted({match.lower() for match in _CLAIM.findall(reply or "")})


def changed_something(trace: list[dict]) -> bool:
    """True when a tool that changes or starts anything worked this turn."""
    return any(entry.get("write") and entry.get("ok") for entry in trace)


def check(reply: str, messages: list[dict], trace: list[dict]) -> Review:
    claims = _claims(reply)
    impossible = [c for c in claims if c in NEVER_FROM_CHAT]
    possible = [c for c in claims if c not in NEVER_FROM_CHAT]
    return Review(
        numbers=grounding.ungrounded_numbers(reply, messages),
        unbacked=[] if changed_something(trace) else possible,
        impossible=impossible,
    )
