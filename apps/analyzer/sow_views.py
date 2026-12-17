"""Master SOW sheet settings, stored per brand so the whole team shares them.

GET  runs/s/<slug>/plan/sow/  -> {tier, edits, saved, updated_at}   (anyone who can see the brand)
POST runs/s/<slug>/plan/sow/  {tier, edits}                         (brand owner or agency admins)
"""

from __future__ import annotations

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import PollingThrottle

from .draft_views import _brand_run
from .models import BrandSow

MAX_EDITED_ROWS = 200
ID_MAX = 64
VALUE_MAX = 120
EDITABLE = ("qty", "sla")


def _clean_edits(raw) -> dict | None:
    """Validated {id: {qty?, sla?}} or None when the shape is wrong."""
    if not isinstance(raw, dict) or len(raw) > MAX_EDITED_ROWS:
        return None
    out: dict[str, dict[str, str]] = {}
    for key, cells in raw.items():
        if not isinstance(key, str) or not 0 < len(key) <= ID_MAX or not isinstance(cells, dict):
            return None
        row = {}
        for field, value in cells.items():
            if field not in EDITABLE or not isinstance(value, str) or len(value) > VALUE_MAX:
                return None
            row[field] = value
        if row:
            out[key] = row
    return out


def _payload(sow: BrandSow | None) -> dict:
    # Seeding a brand's Plan also creates its SOW record. "Saved" means someone on the
    # brand saved the sheet, and every save stamps who did.
    if sow is None or not sow.updated_by:
        return {"tier": BrandSow.Tier.GROWTH, "edits": {}, "saved": False, "updated_at": None}
    return {"tier": sow.tier, "edits": sow.edits, "saved": True, "updated_at": sow.updated_at.isoformat()}


class MasterSowView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        return Response(_payload(BrandSow.objects.filter(organization_id=run.organization_id).first()))

    def post(self, request, slug):
        run, email, err = _brand_run(request, slug, write=True)
        if err:
            return err
        tier = request.data.get("tier")
        if tier not in BrandSow.Tier.values:
            return Response({"detail": "Choose starter, growth or enterprise."}, status=400)
        edits = _clean_edits(request.data.get("edits", {}))
        if edits is None:
            return Response({"detail": "Edits must be quantity or SLA text per activity."}, status=400)
        sow, _ = BrandSow.objects.update_or_create(
            organization_id=run.organization_id, defaults={"tier": tier, "edits": edits, "updated_by": email}
        )
        return Response(_payload(sow))
