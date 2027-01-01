"""Writing the staff audit log. The only module that creates AdminAuditLog rows."""

from __future__ import annotations

import logging

from ..models import AdminAuditLog

logger = logging.getLogger("apps")


def client_ip(request) -> str | None:
    """Best-effort caller IP for the audit row (proxy-aware, never trusted for auth)."""
    if request is None:
        return None
    forwarded = (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
    ip = forwarded or request.META.get("REMOTE_ADDR") or ""
    return ip or None


def record(
    *,
    actor_email: str,
    action: str,
    target: str = "",
    detail: dict | None = None,
    request=None,
    ip: str | None = None,
) -> None:
    """Append one audit row. Never raises into the caller's request: an audit
    failure is logged loudly instead of breaking a read. A background job has no request: it
    passes the ``ip`` it was given."""
    try:
        AdminAuditLog.objects.create(
            actor_email=(actor_email or "")[:254],
            action=action,
            target=(target or "")[:255],
            detail=detail or {},
            ip_address=ip or client_ip(request),
        )
    except Exception:
        logger.exception("admin_console: failed to write audit row (%s)", action)
