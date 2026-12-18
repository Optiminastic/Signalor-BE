"""The JSON answers shared by every endpoint that needs a deletion code."""

from rest_framework import status
from rest_framework.response import Response

from .delete_codes import CodeThrottled, issue_code, send_code_email, verify_and_consume


def code_required() -> Response:
    return Response(
        {"detail": "Enter the code we emailed you to delete this.", "code": "delete_code_required"},
        status=status.HTTP_400_BAD_REQUEST,
    )


def code_invalid() -> Response:
    return Response(
        {"detail": "That code is wrong or has expired. Request a new one.", "code": "delete_code_invalid"},
        status=status.HTTP_400_BAD_REQUEST,
    )


def code_problem(email: str, purpose: str, submitted) -> Response | None:
    """None when ``submitted`` is the right code (now spent), else the refusal to return."""
    if not str(submitted or "").strip():
        return code_required()
    return None if verify_and_consume(email, purpose, str(submitted)) else code_invalid()


def send_code(email: str, purpose: str, what: str) -> Response:
    """Issue and email a code; 429 with a wait time when asked for too many."""
    try:
        code = issue_code(email, purpose)
    except CodeThrottled as exc:
        return Response(
            {
                "detail": "Too many codes requested. Wait a moment and try again.",
                "code": "delete_code_throttled",
                "retry_after": exc.retry_after,
            },
            status=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(exc.retry_after)},
        )
    send_code_email(email, code, what)
    return Response({"sent": True}, status=status.HTTP_202_ACCEPTED)
