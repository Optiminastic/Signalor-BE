"""
Which tools a caller may use: decided in code, before every call, never by the model.

A ``Policy`` names the tool kinds a caller may use and how often any one tool may
run. The chat (the owner is talking to the agent) may use every kind; a routine
run (nobody is watching) may only read and add capped new work to the plan.
No policy can grant an external send: no tool of that kind exists, and external
work only happens through a channel draft the owner approves.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from . import registry
from .registry import Tool
from .results import Failure, ToolKind, ToolResult

RUN_MAX_NEW_TASKS = 5


@dataclass(frozen=True)
class Policy:
    name: str
    kinds: frozenset[ToolKind]
    # Most calls of one tool in a turn or run; tools not listed are unlimited.
    limits: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))

    def allowed_names(self) -> list[str]:
        return [name for name in registry.names() if self._kind_allowed(registry.get(name))]

    def _kind_allowed(self, tool: Tool | None) -> bool:
        return tool is not None and tool.kind in self.kinds


# Each of these asks an outside service, so one message or run can't set off a long string of them.
LIVE_LIMITS = MappingProxyType(
    {"read_page": 5, "get_traffic": 6, "get_search_performance": 6, "check_google_position": 5}
)

# The chat may use every kind; reading the open web only when the owner turns on Search.
CHAT_WITH_SEARCH = Policy("chat+search", frozenset(ToolKind), LIVE_LIMITS)
CHAT = Policy("chat", frozenset(ToolKind) - {ToolKind.WEB}, LIVE_LIMITS)
ROUTINE = Policy(
    "routine",
    frozenset({ToolKind.READ, ToolKind.PLAN}),
    MappingProxyType({**LIVE_LIMITS, "add_calendar_task": RUN_MAX_NEW_TASKS}),
)


# A run that only reports: it reads and summarises, and can change nothing.
BRIEF = Policy("brief", frozenset({ToolKind.READ}), LIVE_LIMITS)


@dataclass(frozen=True)
class Decision:
    tool: Tool | None
    refusal: ToolResult | None  # set when the call must not run

    @property
    def allowed(self) -> bool:
        return self.refusal is None


def decide(policy: Policy, name: str, calls_so_far: Mapping[str, int]) -> Decision:
    """Whether ``name`` may run now under ``policy``, given how often each tool already ran."""
    tool = registry.get(name)
    if tool is None:
        return Decision(None, registry.unknown(name, policy.allowed_names()))
    if tool.kind not in policy.kinds:
        message = f"{name} is not available here."
        return Decision(
            tool, ToolResult.fail(Failure.NOT_ALLOWED, message, "Use only the tools you were given.")
        )
    limit = policy.limits.get(name)
    if limit is not None and calls_so_far.get(name, 0) >= limit:
        message = f"{name} may run at most {limit} times here."
        return Decision(tool, ToolResult.fail(Failure.LIMIT, message, "Finish with what you have."))
    return Decision(tool, None)
