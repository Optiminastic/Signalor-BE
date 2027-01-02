"""What to fix on the brand's site, off it and in its content, with the proof for each fix.

One list feeds the phone dashboard's Fix tab and its Excel file (fix_sheet.py), so both
always say the same. Each fix first says what signalor.ai does about it (fix_offer.py). An account
without a plan sees every problem and the pages it was found on, so it can check that they are
real, but the steps only for the first fix of each group. Steps are left out here, on the server,
so they never reach the browser; that is why these routes are not in the result gate's table.
"""

from __future__ import annotations

import re

from apps.accounts import result_access

from ..action_sync import PILLAR_GROUP, display_pillar
from ..agent_plan import actions_ready
from ..site_audit.mapping import FINDING_PREFIX
from ..site_audit.rule import DEV_STEP
from . import cited_sites, fix_offer, marketplace
from .site_audit_links import SEVERITY_BY_PRIORITY, SEVERITY_ORDER, site_errors_from_findings

ON_PAGE = "on_page"
OFF_PAGE = "off_page"
CONTENT = "content"
GROUPS = (ON_PAGE, OFF_PAGE, CONTENT)
_GROUP_KEYS = {"On-site": ON_PAGE, "Off-page": OFF_PAGE, "Content": CONTENT}

SHEET_SITES = 100
# The sites an account without a plan sees, as on the dashboard.
FREE_SITES = result_access.BLURRED_KEEP_ROWS
# Site Audit findings stop at "high"; other sources also use "critical".
_SEVERITY = {**SEVERITY_BY_PRIORITY, "critical": "critical"}
_NUMBERED = re.compile(r"^\s*\d+[.)]\s*")
_MENTION_TITLE = "get mentioned on "


def has_full_report(run) -> bool:
    """True when the brand's owner sees its actions whole: on a plan, or in the seven open days."""
    owner = run.organization.owner_email if run.organization else run.email
    return result_access.state_for(owner, "actions") == result_access.VISIBLE


def _steps(rec) -> list[str]:
    """The steps in order: the written guide, else the action text's own numbered lines."""
    guide = rec.steps if isinstance(rec.steps, list) else []
    titles = [s.get("title") if isinstance(s, dict) else s for s in guide]
    written = [t.strip() for t in titles if isinstance(t, str) and t.strip()]
    if written:
        return written
    lines = [_NUMBERED.sub("", line).strip() for line in (rec.action or "").splitlines()]
    # The pages stand above the steps here, not below them as on the action page.
    return [line.replace(" listed below", " listed here") for line in lines if line]


def _own_steps(steps: list[str]) -> list[str]:
    """The steps anyone can follow; the web developer's one only when there is nothing else."""
    plain = [step for step in steps if not step.startswith(DEV_STEP)]
    return plain or [step.removeprefix(DEV_STEP).capitalize() for step in steps]


def _pages(rec) -> list[str]:
    found = rec.affected_pages if isinstance(rec.affected_pages, list) else []
    urls = [p.get("url") if isinstance(p, dict) else p for p in found]
    return [u for u in urls if isinstance(u, str) and u.startswith(("http://", "https://"))]


def _item(rec, group: str) -> dict:
    pages = _pages(rec)
    counted = (rec.evidence or {}).get("pages") if isinstance(rec.evidence, dict) else None
    total = counted if isinstance(counted, int) else 0
    return {
        "id": rec.id,
        # What is wrong, for the icon beside each page ("http4xx"); other sources keep their code.
        "kind": rec.finding_code.removeprefix(FINDING_PREFIX),
        "severity": _SEVERITY.get(rec.priority, "notice"),
        "title": rec.title,
        "why": rec.why or "",
        "pages_total": max(total, len(pages)),
        "pages": pages,
        "signalor": fix_offer.for_fix(rec.finding_code, off_page=group == OFF_PAGE, content=group == CONTENT),
        "steps": _own_steps(_steps(rec)),
        "locked": False,
    }


def _open_recommendations(run) -> list:
    """The run's fixes that nobody has marked as done."""
    from ..models import UserAction

    done = UserAction.objects.filter(
        analysis_run=run,
        status__in=(UserAction.ActionStatus.COMPLETED, UserAction.ActionStatus.VERIFIED),
        recommendation__isnull=False,
    ).values("recommendation_id")
    return list(run.recommendations.exclude(id__in=done))


def _grouped(run, skipped_sites: set[str]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {key: [] for key in GROUPS}
    for rec in _open_recommendations(run):
        title = rec.title.strip().lower()
        if title.startswith(_MENTION_TITLE) and title[len(_MENTION_TITLE) :] in skipped_sites:
            continue  # in the list of sites already, or a site nobody can be placed on
        shown = display_pillar(rec.pillar, rec.finding_code)
        group = _GROUP_KEYS[PILLAR_GROUP.get(shown, "On-site")]
        groups[group].append(_item(rec, group))
    for items in groups.values():
        items.sort(key=lambda i: (SEVERITY_ORDER.index(i["severity"]), -i["pages_total"], i["id"]))
    return groups


def _lock_steps(items: list[dict]) -> None:
    """Keep the steps of the first fix, as an example of what a plan gives for all of them."""
    for item in items[1:]:
        item["steps"] = []
        item["locked"] = True


def _problems(run) -> dict | None:
    """How many errors of each kind the crawl found; None when the site was not crawled."""
    errors = site_errors_from_findings(run, (run.site_audit or {}).get("errors"))
    if not errors:
        return None
    return {**errors["counts"], "pages_checked": errors["pages_crawled"]}


def build(run) -> dict:
    """Every open fix by group, worst first, with the steps this account may see."""
    full = has_full_report(run)
    sites, blocked = cited_sites.split_gaps(cited_sites.collect_gaps(run))
    groups = _grouped(run, {g.domain.lower() for g in sites + blocked})
    for items in groups.values():
        if not full:
            _lock_steps(items)
    return {
        "ready": actions_ready(run),
        "full": full,
        "problems": _problems(run),
        "sites_total": len(sites),
        "groups": [
            {
                "key": key,
                "count": len(groups[key]) + (len(sites) if key == OFF_PAGE else 0),
                "items": groups[key],
            }
            for key in GROUPS
        ],
    }


def sheet_context(run) -> dict:
    """The same list with what the Excel file adds: the brand, the date and the sites' names."""
    report = build(run)
    sites, _blocked = cited_sites.split_gaps(cited_sites.collect_gaps(run))
    shown = sites[: SHEET_SITES if report["full"] else FREE_SITES]
    for_sale = marketplace.offers_for([g.domain for g in shown])
    return {
        **report,
        "brand": run.brand_name or (run.organization.name if run.organization else run.url),
        "site": re.sub(r"^https?://", "", run.url or "").removesuffix("/"),
        "checked": run.created_at,
        "sites": [
            {
                "domain": g.domain,
                "prompts": g.prompts_won,
                "signalor": fix_offer.for_site(for_sale=g.domain in for_sale),
            }
            for g in shown
        ],
        "sites_left": len(sites) - len(shown),
    }
