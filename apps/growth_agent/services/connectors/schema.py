"""
A small check of an action's arguments against the JSON schema the provider publishes.

Not a full JSON Schema validator (no new dependency for one use): it covers what the
provider's action schemas use in practice - types, required fields, enums, nested
objects and lists, and "any of" alternatives. Anything it does not understand is
allowed, so it can only catch a mistake early, never block a valid change.
"""

from __future__ import annotations

from typing import Any

MAX_ERRORS = 6
VALUE_CHARS = 40
_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
    "null": (type(None),),
}


def _is(value: Any, name: str) -> bool:
    kinds = _TYPES.get(name)
    if kinds is None:
        return True  # a type we do not know is not ours to refuse
    if isinstance(value, bool) and name in ("number", "integer"):
        return False  # in Python a bool is an int; in JSON it is not a number
    return isinstance(value, kinds)


def _type_error(value: Any, wanted: Any, path: str) -> str | None:
    names = [wanted] if isinstance(wanted, str) else [n for n in wanted or [] if isinstance(n, str)]
    if not names or any(_is(value, name) for name in names):
        return None
    shown = repr(value)[:VALUE_CHARS]
    return f"{path or 'arguments'} should be {' or '.join(names)}, not {shown}"


def _children(value: Any, schema: dict, path: str) -> list[str]:
    errors: list[str] = []
    if isinstance(value, dict):
        for name in schema.get("required") or []:
            if name not in value:
                errors.append(f"{path + '.' if path else ''}{name} is required")
        for name, sub in (schema.get("properties") or {}).items():
            if name in value and isinstance(sub, dict):
                errors.extend(problems(value[name], sub, f"{path + '.' if path else ''}{name}"))
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            errors.extend(problems(item, schema["items"], f"{path}.{index}" if path else str(index)))
    return errors


def problems(value: Any, schema: dict, path: str = "") -> list[str]:
    """What is wrong with ``value`` for this schema, as short sentences; empty when it fits."""
    options = schema.get("anyOf") or schema.get("oneOf")
    if isinstance(options, list) and options:
        tries = [problems(value, option, path) for option in options if isinstance(option, dict)]
        return [] if not tries or any(not found for found in tries) else min(tries, key=len)[:MAX_ERRORS]
    wrong_type = _type_error(value, schema.get("type"), path)
    if wrong_type:
        return [wrong_type]
    allowed = schema.get("enum")
    if isinstance(allowed, list) and value not in allowed:
        return [f"{path or 'arguments'} must be one of {allowed[:8]}"]
    return _children(value, schema, path)[:MAX_ERRORS]
