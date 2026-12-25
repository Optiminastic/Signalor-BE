"""
The chat's view of the Growth Agent tool table (``services/agent/registry.py``).

Kept as a thin adapter so the chat keeps its contract: ``specs()`` for the model,
``dispatch()`` returning the JSON the model reads, and ``WRITE_TOOLS`` for the
trace shown to the owner. The chat may use every tool kind (``policy.CHAT``).
"""

from __future__ import annotations

from ...models import GrowthProgram
from ..agent import policy, registry
from ..agent.results import ToolKind, render

# What changes nothing: reading (the brand's data, the web, a connected app), and showing the
# owner a question or a button. Everything else is shown to the owner as a change.
_READING_KINDS = frozenset({ToolKind.READ, ToolKind.WEB, ToolKind.ASK})
_APP_READS = frozenset({"list_connected_apps", "find_app_actions", "read_from_app", "get_app_writes"})
WRITE_TOOLS = frozenset(
    tool.name for tool in registry.TOOLS if tool.kind not in _READING_KINDS and tool.name not in _APP_READS
)


def specs() -> list[dict]:
    return registry.specs(policy.CHAT.allowed_names())


def dispatch(program: GrowthProgram, name: str, args: dict) -> str:
    tool = registry.get(name)
    if tool is None:
        return render(registry.unknown(name, policy.CHAT.allowed_names()))
    return render(registry.call(program, tool, args))
