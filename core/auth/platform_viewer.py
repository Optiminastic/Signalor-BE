"""Platform viewers: Signalor staff who may open any customer's dashboard, read-only.

How it works. A viewer signs in normally. To look at a customer's dashboard the website
sends, with the viewer's own verified login, the header ``X-View-As-Owner: <owner email>``.
The JWT authentication class then:

- refuses the header from anyone not listed in ``settings.PLATFORM_VIEWER_EMAILS`` (403);
- refuses every non-read method (POST/PUT/PATCH/DELETE) while viewing as someone (403),
  so nothing can be changed, re-run, ordered or spent on a customer's behalf;
- for reads, authenticates the request AS the owner, so every endpoint's existing owner
  scoping applies unchanged, and logs who looked at whose data.

Without the header a viewer is an ordinary user. The list itself lives only in the
server environment, so the power cannot be granted from inside the app.
"""

from __future__ import annotations

from django.conf import settings

VIEW_AS_HEADER = "HTTP_X_VIEW_AS_OWNER"
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def is_platform_viewer(email: str | None) -> bool:
    normalized = (email or "").strip().lower()
    return bool(normalized) and normalized in getattr(settings, "PLATFORM_VIEWER_EMAILS", [])


def requested_owner(request) -> str:
    """The owner email named by the view-as header, normalized; empty when absent."""
    return (request.META.get(VIEW_AS_HEADER) or "").strip().lower()
