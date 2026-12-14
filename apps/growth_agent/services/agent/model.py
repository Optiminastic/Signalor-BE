"""
The model port: one tool-calling turn, typed.

``OpenRouterModel`` wraps ``core.llm.client.ask_llm_with_tools`` (API key, model
map, prompt caching and call log live there). ``ScriptedModel`` replays fixed
turns with no network, for tests and evals; it records what it was sent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Protocol

from core.llm.client import ask_llm_with_tools

FAILED_REASONS = frozenset({"no_key", "error"})


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class ModelTurn:
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    message: dict = field(default_factory=dict)  # appended to the transcript verbatim
    ok: bool = True
    cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ModelClient(Protocol):
    def complete(self, messages: list[dict], tools: list[dict], *, max_tokens: int) -> ModelTurn: ...


def _turn_from(out: dict) -> ModelTurn:
    if out.get("finish_reason") in FAILED_REASONS:
        return ModelTurn(ok=False)
    usage = out.get("usage") or {}
    calls = tuple(
        ToolCall(c.get("id", ""), c.get("name", ""), c.get("arguments") or {})
        for c in out.get("tool_calls") or []
    )
    return ModelTurn(
        text=out.get("text", ""),
        tool_calls=calls,
        message=out.get("message") or {},
        cost_usd=float(usage.get("cost", 0.0) or 0.0),
        prompt_tokens=int(usage.get("prompt_tokens", 0) or 0),
        completion_tokens=int(usage.get("completion_tokens", 0) or 0),
    )


@dataclass(frozen=True)
class OpenRouterModel:
    provider: str = "sonnet"
    purpose: str = "growth-agent"
    temperature: float = 0.0
    call: Callable[..., dict] = ask_llm_with_tools  # injectable for tests

    def complete(self, messages: list[dict], tools: list[dict], *, max_tokens: int) -> ModelTurn:
        out = self.call(
            messages,
            tools,
            preferred_provider=self.provider,
            max_tokens=max_tokens,
            temperature=self.temperature,
            purpose=self.purpose,
        )
        return _turn_from(out)


def scripted_call(name: str, arguments: dict | None = None, call_id: str = "") -> ToolCall:
    return ToolCall(call_id or f"call_{name}", name, arguments or {})


def scripted_turn(*calls: ToolCall, text: str = "", cost_usd: float = 0.0) -> ModelTurn:
    message = {
        "role": "assistant",
        "content": text,
        "tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": "{}"}} for c in calls
        ],
    }
    return ModelTurn(text=text, tool_calls=tuple(calls), message=message, cost_usd=cost_usd)


class ScriptedModel:
    """Returns the given turns in order; after the last one, answers with ``final_text``."""

    def __init__(self, turns: Iterable[ModelTurn], final_text: str = "Done.") -> None:
        self._turns = list(turns)
        self._final = final_text
        self.requests: list[tuple[list[dict], list[dict]]] = []

    def complete(self, messages: list[dict], tools: list[dict], *, max_tokens: int) -> ModelTurn:
        self.requests.append(([dict(m) for m in messages], tools))
        if self._turns:
            return self._turns.pop(0)
        return ModelTurn(text=self._final, message={"role": "assistant", "content": self._final})
