"""
A deterministic check that the figures in a reply came from somewhere.

Every number the agent states should appear in what it was given this turn: the
system prompt (brand context, dashboard snapshot, memory) or a tool result.
This module finds the ones that do not. It is a signal for evals and logs, not
a gate: a reply is never blocked or rewritten because of it.

Small whole numbers are ignored: they are list numbering, counts the model
makes itself ("3 things to do") and ordinary words-as-digits.
"""

from __future__ import annotations

import re

# 1,240 / 34.5 / 50 - with an optional sign; a trailing % or unit is not part of the number.
_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
SMALL_WHOLE_NUMBER = 10
EVIDENCE_ROLES = ("system", "tool")


def _normalise(token: str) -> str:
    """One spelling per value: no sign, no thousands commas, no trailing zeros."""
    text = token.lstrip("-").replace(",", "")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.lstrip("0") or "0"


def numbers_in(text: str) -> set[str]:
    return {_normalise(match) for match in _NUMBER.findall(text or "")}


def _is_small_whole(value: str) -> bool:
    return value.isdigit() and int(value) <= SMALL_WHOLE_NUMBER


def evidence_text(messages: list[dict]) -> str:
    """What the model was given this turn: the system prompt and every tool result."""
    parts = [str(m.get("content") or "") for m in messages if m.get("role") in EVIDENCE_ROLES]
    return "\n".join(parts)


def _with_date_parts(evidence: str) -> str:
    """Lets "December 23" or "2026" match an ISO date in the evidence."""
    dates = _ISO_DATE.findall(evidence)
    return evidence + " " + " ".join(part for d in dates for part in d.split("-"))


def ungrounded_numbers(reply: str, messages: list[dict]) -> list[str]:
    """Figures stated in ``reply`` that appear nowhere in the turn's evidence, sorted."""
    known = numbers_in(_with_date_parts(evidence_text(messages)))
    stated = {n for n in numbers_in(reply) if not _is_small_whole(n)}
    return sorted(stated - known)
