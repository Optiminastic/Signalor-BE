"""
Start a new brand's Plan from the Master SOW instead of from raw audit findings.

The 30-activity template is the one the Plan tab's Master SOW Sheet shows
(``master-sow.json`` in the website). ``data/master_sow.json`` is a copy of that
file: change both together. Each activity becomes a deliverable titled
``TECH-01 · <activity>``, the same shape as "Add to Forecast" on the sheet, so the
sheet can tell which activities are already planned and the website can look up an
activity's quantity and SLA from the id in the title.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from apps.organizations.models import Organization

from ..models import AnalysisRun, BrandSow, PlanDeliverable

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "data" / "master_sow.json"
P, Own = PlanDeliverable.Pillar, PlanDeliverable.Owner

# The Plan's pillars are the four delivery tracks: local work is off-page and
# analytics is technical (same mapping as the sheet's "Add to Forecast").
FORECAST_PILLAR = {
    "technical": P.TECHNICAL,
    "schema": P.SCHEMA,
    "content": P.CONTENT,
    "off_page": P.OFF_PAGE,
    "local": P.OFF_PAGE,
    "analytics": P.TECHNICAL,
}


@lru_cache(maxsize=1)
def template() -> list[dict]:
    """The 30 activities, in sheet order."""
    return json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))


def owner_of(owner: str) -> str:
    """Who the work waits on: the last party named ("Agency → Client Dev" waits on the developer)."""
    last = owner.split("→")[-1]
    lowered = last.lower()
    if "client dev" in lowered:
        return Own.CLIENT_DEV
    if "client content" in lowered:
        return Own.CLIENT_CONTENT
    return Own.AGENCY


def item_for(activity: dict) -> dict:
    """An activity as the fields a new deliverable needs."""
    return {
        "title": f"{activity['id']} · {activity['activity']}"[:255],
        "pillar": FORECAST_PILLAR[activity["pillar"]],
        "owner": owner_of(activity["owner"]),
    }


@transaction.atomic
def seed_if_new(run: AnalysisRun) -> int:
    """
    Give a brand that has never had a plan the 30 SOW activities. Returns how many were added.

    "Never had a plan" means no deliverable rows at all, deleted ones included, so a brand
    that cleared its plan is not filled again, and one with its own plan is left alone.
    """
    if not run.organization_id:
        return 0
    # Serialise first opens: two requests at once must not both seed.
    org = Organization.objects.select_for_update().get(pk=run.organization_id)
    if PlanDeliverable.objects.filter(organization_id=org.pk).exists():
        return 0
    sow, _ = BrandSow.objects.get_or_create(organization_id=org.pk)
    if sow.plan_seeded_at:
        return 0

    from .plan import RESPONSIBILITY  # imported here: plan.py imports this module's helpers

    rows = []
    for activity in template():
        item = item_for(activity)
        agency, client = RESPONSIBILITY[item["pillar"]]
        rows.append(
            PlanDeliverable(
                organization_id=org.pk,
                agency_responsibility=agency,
                client_responsibility=client,
                created_by_email=org.owner_email,
                **item,
            )
        )
    PlanDeliverable.objects.bulk_create(rows)
    sow.plan_seeded_at = timezone.now()
    sow.save(update_fields=["plan_seeded_at", "updated_at"])
    return len(rows)


def has_sow_plan(organization_id: int) -> bool:
    """True when the brand's plan was started from the SOW (not just one activity added to it)."""
    return BrandSow.objects.filter(organization_id=organization_id, plan_seeded_at__isnull=False).exists()
