"""One crawl, one story: the Website tab and the Overview's Site errors read the findings
that Actions are made from (pre-launch audit #08).

Applied when the data is served, not when the run is stored, so runs analysed before
this change get readable labels and action links too.
"""

from __future__ import annotations

from ..models import AnalysisRun, UserAction
from ..site_audit.mapping import check_finding_code, check_label

# Action priority -> the Site errors card's severity.
SEVERITY_BY_PRIORITY = {"high": "critical", "medium": "warning", "low": "notice"}
SEVERITY_ORDER = ("critical", "warning", "notice")
# Rows the Overview card lists (as services/site_audit/overview.py TOP_ERRORS).
TOP_ERRORS = 6


def _action_ids(run: AnalysisRun, codes: set[str]) -> dict[str, int]:
    """The newest action of the run's brand for each finding code."""
    if not codes or run.organization_id is None:
        return {}
    rows = (
        UserAction.objects.filter(
            analysis_run__organization_id=run.organization_id,
            recommendation__finding_code__in=codes,
        )
        .order_by("-created_at")
        .values_list("recommendation__finding_code", "id")
    )
    out: dict[str, int] = {}
    for code, action_id in rows:
        out.setdefault(code, action_id)
    return out


def link_codoseo_checks(run: AnalysisRun, crawl: dict | None) -> dict | None:
    """The crawl with each check's readable label, finding code and action id (if any)."""
    if not crawl:
        return crawl
    checks = crawl.get("checks") or {}
    codes = {cid: check_finding_code(cid) for cid in checks}
    actions = _action_ids(run, {c for c in codes.values() if c})
    linked = {
        cid: {
            **c,
            "label": check_label(cid, c.get("title")),
            "finding_code": codes[cid],
            "action_id": actions.get(codes[cid] or ""),
        }
        for cid, c in checks.items()
    }
    return {**crawl, "checks": linked}


def site_errors_from_findings(run: AnalysisRun, errors: dict | None) -> dict | None:
    """The Overview's Site errors listing the run's findings (what Actions are made of),
    instead of every engine's raw issues. Page and link counts stay the crawl's own."""
    if not errors:
        return errors
    recs = list(
        run.recommendations.filter(finding_code__startswith="sa:").values("title", "priority", "evidence")
    )
    if not recs:
        return errors
    items = sorted(
        (
            {
                "severity": SEVERITY_BY_PRIORITY.get(r["priority"], "notice"),
                "text": r["title"],
                "pages": (r["evidence"] or {}).get("pages"),
            }
            for r in recs
        ),
        key=lambda i: (SEVERITY_ORDER.index(i["severity"]), -(i["pages"] or 0)),
    )
    return {
        **errors,
        "counts": {s: sum(1 for i in items if i["severity"] == s) for s in SEVERITY_ORDER},
        "top": items[:TOP_ERRORS],
        "all": items,
    }
