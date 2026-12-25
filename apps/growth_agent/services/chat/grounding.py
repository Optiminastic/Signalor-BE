"""
A deterministic check that the figures in a reply came from somewhere.

Every number the agent states should come from what it was given this turn: the
system prompt (brand context, dashboard snapshot, memory), a tool result, or
an earlier reply in the chat. This module finds the ones that do not; ``review`` sends
such a reply back to the model once to be corrected.

A figure counts as supported when it is in the evidence, is a rounding of one
(34.48 said as 34.5, 0.345 said as 34.5%), or is the sum or difference of two
("up 12 points" from 30 and 42). Small whole numbers are ignored: they are list
numbering, counts the model makes itself ("3 things to do") and ordinary
words-as-digits.
"""

from __future__ import annotations

import re

# 1,240 / 34.5 / 50 - with an optional sign; a trailing % or unit is not part of the number.
_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
SMALL_WHOLE_NUMBER = 10
# Earlier replies count: their figures were checked when they were written. The owner's own
# messages do not: a figure they typed is not data about their brand.
EVIDENCE_ROLES = ("system", "tool", "assistant")
PERCENT = 100
# Sums and differences are only tried on a turn with this many figures or fewer.
MAX_FIGURES_FOR_PAIRS = 300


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
    """What the turn rests on: the system prompt, tool results and earlier replies."""
    parts = [str(m.get("content") or "") for m in messages if m.get("role") in EVIDENCE_ROLES]
    return "\n".join(parts)


def _with_date_parts(evidence: str) -> str:
    """Lets "December 23" or "2026" match an ISO date in the evidence."""
    dates = _ISO_DATE.findall(evidence)
    return evidence + " " + " ".join(part for d in dates for part in d.split("-"))


def _decimals(value: str) -> int:
    return len(value.split(".")[1]) if "." in value else 0


def _is_rounding(value: str, known: list[float]) -> bool:
    """34.5 for 34.4827, or for the fraction 0.345 shown as a percentage."""
    places, target = _decimals(value), float(value)
    return any(round(k, places) == target or round(k * PERCENT, places) == target for k in known)


def _is_sum_or_difference(value: str, known: list[float]) -> bool:
    if len(known) > MAX_FIGURES_FOR_PAIRS:
        return False
    places, target = _decimals(value), float(value)
    return any(
        round(abs(a - b), places) == target or round(a + b, places) == target
        for index, a in enumerate(known)
        for b in known[index + 1 :]
    )


def ungrounded_numbers(reply: str, messages: list[dict]) -> list[str]:
    """Figures stated in ``reply`` that the turn's evidence does not support, sorted."""
    known = numbers_in(_with_date_parts(evidence_text(messages)))
    missing = {n for n in numbers_in(reply) if not _is_small_whole(n)} - known
    if not missing:
        return []
    values = [float(k) for k in known]
    return sorted(n for n in missing if not _is_rounding(n, values) and not _is_sum_or_difference(n, values))
