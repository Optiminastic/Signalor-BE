"""
Tool kinds and tool results: the shapes every tool call speaks.

A tool's ``kind`` says what it may change; ``policy`` decides from it, in code,
whether a caller may use the tool. A tool's result is a ``ToolResult``: data on
success, or a typed failure with a short hint the model can act on. Results are
rendered for the model under a size budget.
"""

from __future__ import annotations

import difflib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum

# Roomy enough for a full month plan (about 9,000 characters); a cut result loses the end of a list.
DEFAULT_RESULT_CHARS = 20_000
NEAREST_MATCHES = 3
NEAREST_CUTOFF = 0.5
TRUNCATED_MARK = "[truncated: ask a narrower question for the rest]"


class ToolKind(StrEnum):
    READ = "read"  # reads the brand's data; changes nothing
    CHECK = "check"  # starts a paid or slow check (ranks, keywords, social)
    PLAN = "plan"  # adds new work to the month plan
    APP = "app"  # reads the brand's connected apps (Webflow, Notion, ...); chat only
    WEB = "web"  # reads the open web (only when the owner turns on Search)
    DRAFT = "draft"  # writes drafts now (model cost); each still needs the owner's approval to send
    EDIT = "edit"  # changes the owner's existing tasks (skip, restore, move)
    CONTROL = "control"  # program settings (pause, resume, targets, whole channels)
    MEMORY = "memory"  # saves or deletes a note the owner asked the agent to keep; chat only
    ASK = "ask"  # shows the owner a question, a connect button or a shortcut; changes nothing; chat only


class Failure(StrEnum):
    NOT_FOUND = "not_found"
    INVALID = "invalid"
    LIMIT = "limit"
    NOT_ALLOWED = "not_allowed"
    UNAVAILABLE = "unavailable"
    CRASHED = "crashed"


@dataclass(frozen=True)
class ToolResult:
    data: dict = field(default_factory=dict)
    failure: Failure | None = None
    message: str = ""
    hint: str = ""
    # Ids of rows a write changed, re-read by verification before a run reports success.
    changed: tuple[int, ...] = ()
    # A short headline for the owner, e.g. "scanned 1,240 citations" (shown beside "Used 4 tools").
    stat: str = ""
    # A display-ready card for the owner, shown under the chat reply. Never sent to the model.
    card: dict | None = None
    # Something the owner can act on, shown under the chat reply: a connect button, a question
    # with choices, or a shortcut (``owner_prompts``). Never sent to the model.
    prompt: dict | None = None

    @property
    def ok(self) -> bool:
        return self.failure is None

    @classmethod
    def success(
        cls, data: dict, *, changed: Iterable[int] = (), stat: str = "", card: dict | None = None
    ) -> ToolResult:
        return cls(data=data, changed=tuple(changed), stat=stat, card=card)

    @classmethod
    def fail(
        cls, failure: Failure, message: str, hint: str = "", *, prompt: dict | None = None
    ) -> ToolResult:
        return cls(failure=failure, message=message, hint=hint, prompt=prompt)

    @classmethod
    def from_handler(cls, value: dict) -> ToolResult:
        """Existing handlers return a dict, with an ``error`` key when they refuse."""
        if isinstance(value, dict) and "error" in value:
            return cls.fail(Failure.INVALID, str(value["error"]))
        return cls.success(value if isinstance(value, dict) else {"result": value})


def nearest(name: str, options: Iterable[str]) -> list[str]:
    """The closest valid names, for a hint after a typo or an invented name."""
    return difflib.get_close_matches(name, list(options), n=NEAREST_MATCHES, cutoff=NEAREST_CUTOFF)


def _payload(result: ToolResult) -> dict:
    if result.ok:
        return result.data
    payload = {"error": result.message, "failure": str(result.failure)}
    if result.hint:
        payload["hint"] = result.hint
    return payload


def render(result: ToolResult, max_chars: int = DEFAULT_RESULT_CHARS) -> str:
    """The JSON the model reads. Success data stays at the top level (the chat's contract)."""
    text = json.dumps(_payload(result), default=str)
    if len(text) <= max_chars:
        return text
    return json.dumps({"partial": text[:max_chars], "note": TRUNCATED_MARK})
