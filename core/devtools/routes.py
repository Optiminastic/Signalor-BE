"""Route catalogue for the API explorer: every /api/ endpoint Django knows about.

Built from the URL config itself, so it can never drift from the real routes. For
each endpoint: methods, path parameters, permissions, throttles, docstrings, and
input hints (query/body fields the view's code reads, serializer fields). Pure
introspection - nothing here calls a view or touches the database."""

from __future__ import annotations

import inspect
import re
from collections.abc import Iterator

from django.urls import URLPattern, URLResolver, get_resolver

API_PREFIX = "api/"
EXPLORER_PREFIX = "api/_explorer/"
HIDDEN_METHODS = frozenset({"options", "head", "trace"})
ROUTE_PARAM_RE = re.compile(r"<(?:\w+:)?(\w+)>")
REGEX_PARAM_RE = re.compile(r"\(\?P<(\w+)>[^)]*\)")
QUERY_HINT_RE = re.compile(r"query_params\.get(?:list)?\(\s*[\"']([\w-]+)[\"']")
BODY_HINT_RE = re.compile(r"\bdata\.get(?:list)?\(\s*[\"']([\w-]+)[\"']")
IDENTITY_MARKERS = ("resolve_request_email", "verified_email", "_scoped_run")


def _clean(pattern: str) -> str:
    """A URL pattern as a readable path: regex anchors dropped, named groups as <name>."""
    pattern = pattern.lstrip("^").rstrip("$").replace("\\.", ".")
    pattern = REGEX_PARAM_RE.sub(lambda m: f"<{m.group(1)}>", pattern)
    return ROUTE_PARAM_RE.sub(lambda m: f"<{m.group(1)}>", pattern)  # <str:slug> -> <slug>


def _walk(patterns, prefix: str = "") -> Iterator[tuple[str, URLPattern]]:
    for p in patterns:
        part = _clean(str(p.pattern))
        if isinstance(p, URLResolver):
            yield from _walk(p.url_patterns, prefix + part)
        elif isinstance(p, URLPattern):
            yield prefix + part, p


def _own_doc(obj) -> str:
    """The object's own docstring; never one inherited from a framework base class."""
    doc = obj.__dict__.get("__doc__") if isinstance(obj, type) else getattr(obj, "__doc__", None)
    return inspect.cleandoc(doc) if doc else ""


def _view_class(callback):
    return getattr(callback, "cls", None) or getattr(callback, "view_class", None)


def _methods(callback, cls) -> list[dict]:
    actions = getattr(callback, "actions", None)  # DRF viewsets: {"get": "list", ...}
    if actions:
        names = [(m, getattr(cls, a, None)) for m, a in actions.items()]
    elif cls is not None:
        names = [(m, getattr(cls, m)) for m in cls.http_method_names if hasattr(cls, m)]
    else:
        names = [("get", callback)]
    return [
        {"method": m.upper(), "doc": _own_doc(fn) if fn else ""} for m, fn in names if m not in HIDDEN_METHODS
    ]


def _source(cls) -> str:
    try:
        return inspect.getsource(cls)
    except (OSError, TypeError):
        return ""


def _serializer_fields(cls) -> list[str]:
    serializer = getattr(cls, "serializer_class", None)
    if serializer is None:
        return []
    try:
        return list(serializer().fields)
    except Exception:  # noqa: BLE001 - a hint only; some serializers need context
        return []


def _names(classes) -> list[str]:
    return [c.__name__ for c in (classes or [])]


def _endpoint(path: str, pattern: URLPattern) -> dict:
    cls = _view_class(pattern.callback)
    src = _source(cls) if cls else ""
    return {
        "path": f"/{path}",
        "name": pattern.name or "",
        "group": path.removeprefix(API_PREFIX).split("/", 1)[0] or "root",
        "view": cls.__name__ if cls else getattr(pattern.callback, "__name__", ""),
        "doc": _own_doc(cls) if cls else "",
        "methods": _methods(pattern.callback, cls),
        "path_params": ROUTE_PARAM_RE.findall(path),
        "query_hints": sorted(set(QUERY_HINT_RE.findall(src))),
        "body_hints": sorted(set(BODY_HINT_RE.findall(src))),
        "serializer_fields": _serializer_fields(cls) if cls else [],
        "permissions": _names(getattr(cls, "permission_classes", None)),
        "throttles": _names(getattr(cls, "throttle_classes", None)),
        "uses_identity": any(m in src for m in IDENTITY_MARKERS),
    }


def api_routes() -> list[dict]:
    """Every /api/ endpoint (the explorer's own excluded), sorted by path, one entry per path."""
    seen: dict[str, dict] = {}
    for path, pattern in _walk(get_resolver().url_patterns):
        if path.startswith(API_PREFIX) and not path.startswith(EXPLORER_PREFIX) and path not in seen:
            seen[path] = _endpoint(path, pattern)
    return [seen[p] for p in sorted(seen)]
