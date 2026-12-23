"""
Whose data an area may read: always the program's own brand, never a model argument.

``BrandScope`` is built once per tool call or snapshot from the program. It also
keeps the Overview KPIs for that call, because several areas read them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from apps.analyzer.models import AnalysisRun
from apps.analyzer.services.prompt_kpis import DEFAULT_DAYS, prompt_kpis, window_for_days
from apps.organizations.models import Organization

from ...models import GrowthProgram
from ..execution.brand import latest_complete_run

DEFAULT_LIMIT = 10
MAX_LIMIT = 25
MAX_FOCUS_CHARS = 120


@dataclass(frozen=True)
class Query:
    """What the model asked for, already cleaned."""

    focus: str = ""
    limit: int = DEFAULT_LIMIT

    @classmethod
    def from_args(cls, args: dict) -> Query:
        try:
            limit = int(args.get("limit") or DEFAULT_LIMIT)
        except (TypeError, ValueError):
            limit = DEFAULT_LIMIT
        focus = str(args.get("focus") or "").strip()[:MAX_FOCUS_CHARS]
        return cls(focus=focus, limit=max(1, min(limit, MAX_LIMIT)))


@dataclass
class BrandScope:
    organization: Organization
    run: AnalysisRun | None  # the latest finished analysis; None before the first one
    _kpis: dict | None = field(default=None, repr=False)

    def kpis(self) -> dict:
        """The Overview KPIs for the last 30 days (the dashboard's default range)."""
        if self.run is None:
            return {}
        if self._kpis is None:
            self._kpis = prompt_kpis(self.run, window_for_days(DEFAULT_DAYS))
        return self._kpis


def scope_for(program: GrowthProgram) -> BrandScope:
    organization = program.organization
    return BrandScope(organization=organization, run=latest_complete_run(organization))
