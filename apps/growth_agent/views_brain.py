"""The agent's brain: one map of what it runs, can do, is told and can read, for the owner.

GET programs/<slug>/brain/ -> {"nodes": [...], "edges": [...], "always_loaded": {"used", "cap"}}

Read-only. Every lookup goes through the program scoped to the signed-in person, so
another brand's slug is a 404, never data.
"""

from __future__ import annotations

from rest_framework.response import Response

from .services.brain import map as brain_map
from .views import GrowthBaseView
from .views_control import _program_or_404


class BrainView(GrowthBaseView):
    def get(self, request, org_slug: str):
        program, missing = _program_or_404(request, org_slug)
        return missing or Response(brain_map.build(program))
