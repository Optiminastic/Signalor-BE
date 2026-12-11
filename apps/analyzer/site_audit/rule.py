"""The shape of one catalogue entry: what signalor.ai tells a customer about a kind of issue.

Every entry is written for a business owner, not a developer: the label says what is
wrong in everyday words, ``why`` says why it matters, and the steps say what to do. The
technical detail goes in a last step addressed to the web developer (DEV_STEP), so the
owner can forward it as is.
"""

from __future__ import annotations

from dataclasses import dataclass

XP_BY_PRIORITY = {"high": 60, "medium": 40, "low": 20}
EASY_MAX_MINUTES = 20  # up to this much work counts as "easy"
DEV_STEP = "For your web developer: "
TECHNICAL_DETAIL = "Technical detail: "  # prefix of a tool's own wording, kept for the developer


@dataclass(frozen=True)
class Rule:
    label: str
    pillar: str
    priority: str  # high | medium | low
    minutes: int  # realistic effort for the whole fix
    code_fixable: bool  # can an in-repo code change fix it (the GitHub agent)?
    why: str
    steps: tuple[str, ...]

    @property
    def difficulty(self) -> str:
        return "easy" if self.minutes <= EASY_MAX_MINUTES else "medium"

    @property
    def xp(self) -> int:
        return XP_BY_PRIORITY[self.priority]

    def guide(self) -> str:
        """The fix steps as the numbered markdown list the action page renders."""
        return "\n".join(f"{n}. {step}" for n, step in enumerate(self.steps, start=1))


def rule(label, pillar, priority, minutes, code_fixable, why, *steps, dev: str = "") -> Rule:
    """One entry; ``dev`` becomes the closing "For your web developer" step."""
    all_steps = (*steps, f"{DEV_STEP}{dev}") if dev else steps
    return Rule(label, pillar, priority, minutes, code_fixable, why, tuple(all_steps))
