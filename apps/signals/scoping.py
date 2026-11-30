"""Resolve the brand behind a run slug, scoped like every run endpoint."""

from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response

from apps.analyzer.views._shared import _scoped_run


def org_for(request, slug):
    """(run, organization, None) or (None, None, error response). A verified caller
    outside the brand gets 404 from _scoped_run."""
    run, err = _scoped_run(request, slug)
    if err is not None:
        return None, None, err
    if run.organization is None:
        return (
            None,
            None,
            Response({"detail": "Run has no organization."}, status=status.HTTP_400_BAD_REQUEST),
        )
    return run, run.organization, None
