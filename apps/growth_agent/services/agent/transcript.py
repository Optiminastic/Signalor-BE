"""
Keeps what is sent to the model valid and bounded.

Messages are never dropped (a tool result without its call, or the reverse, is
rejected by the provider). Instead, tool results the model has already read,
beyond the last ``keep_recent`` of them, are shortened. Results it has not read
yet (everything after its latest message) always go through whole.
"""

from __future__ import annotations

KEEP_RECENT_RESULTS = 8
OLD_RESULT_CHARS = 600
SHORTENED_NOTE = " ...[shortened: older result]"


def compact(
    messages: list[dict], keep_recent: int = KEEP_RECENT_RESULTS, old_chars: int = OLD_RESULT_CHARS
) -> list[dict]:
    """A copy of ``messages`` with old tool results shortened; the input is not changed."""
    # Results after the last assistant message have not been read by the model yet:
    # they are never shortened, however many tools it called at once.
    assistants = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]
    read_until = assistants[-1] if assistants else 0
    tool_positions = [i for i, m in enumerate(messages) if m.get("role") == "tool" and i < read_until]
    old = set(tool_positions[:-keep_recent] if keep_recent else tool_positions)
    out = []
    for index, message in enumerate(messages):
        content = message.get("content")
        if index in old and isinstance(content, str) and len(content) > old_chars:
            message = {**message, "content": content[:old_chars] + SHORTENED_NOTE}
        out.append(message)
    return out


def tool_message(call_id: str, content: str) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": content}
