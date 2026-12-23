"""
What the chat composer shows under the message box: the brand's connected tools
and how many tools the agent can use ("GSC and Bing Webmaster connected · Agent · 24 tools").

Built from the chat's own ``get_connections`` tool, so the composer and the
agent always agree on what is connected.
"""

from __future__ import annotations

from ...models import GrowthProgram
from ..chat import status_tools
from ..connectors import service as connector_service
from . import policy

NOT_SET_UP = frozenset({"not_connected", "no_property"})
PLATFORM_LABELS = {"wordpress": "WordPress", "github": "GitHub"}


def _connected(connections: dict) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if connections["search_console"]["status"] not in NOT_SET_UP:
        found.append(("search_console", "GSC"))
    if connections["bing_weekly_sending"]["enabled"]:
        found.append(("bing", "Bing Webmaster"))
    if connections["gmail"]["connected"]:
        found.append(("gmail", "Gmail"))
    if connections["buffer"].get("connected"):
        found.append(("buffer", "Buffer"))
    for label, on in connections["contact_finders"]["connected"].items():
        if on:
            found.append((label.lower(), label))
    platform = connections["publishing"]["platform"]
    if platform != "none":
        found.append((platform, PLATFORM_LABELS.get(platform, platform.title())))
    return found


def agent_status(program: GrowthProgram) -> dict:
    connections = status_tools.get_connections(program, {})
    # The brand's own tools first, then any extra apps connected through the provider.
    connected = [*_connected(connections), *connector_service.connected_names(program.organization)]
    return {
        "connected": [{"key": key, "label": label} for key, label in connected],
        "tools": len(policy.CHAT.allowed_names()),
    }
