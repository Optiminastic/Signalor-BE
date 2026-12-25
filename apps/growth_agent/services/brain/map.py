"""
The whole brain map for one brand: every item, and the links between them.

A link says how one item uses another: a job uses a kind of tool, a kind of tool reads
or writes what the agent knows, and some of it comes from an outside tool. Links are
derived from the same policy and tool tables the agent runs on.
"""

from __future__ import annotations

from ...models import GrowthProgram
from ..agent.results import ToolKind
from ..context.areas import AREAS
from ..context.scope import scope_for
from . import nodes

USES = "uses"
READS = "reads"
WRITES = "writes"
SUMMARISES = "summarises"
SENDS = "sends through"
FROM = "data from"

# What a kind of tool touches, beyond the dashboard areas and connected apps added below.
SKILL_LINKS: tuple[tuple[ToolKind, str, str], ...] = (
    (ToolKind.READ, nodes.WEBSITE, READS),
    (ToolKind.MEMORY, nodes.MEMORY, WRITES),
    (ToolKind.DRAFT, nodes.GMAIL, SENDS),
    (ToolKind.DRAFT, nodes.FINDERS, USES),
    (ToolKind.DRAFT, nodes.BUFFER, SENDS),
    (ToolKind.DRAFT, nodes.PUBLISHING, SENDS),
    (ToolKind.CHECK, nodes.SEARCH_CONSOLE, USES),
)
# Dashboard areas whose figures come from an outside tool.
AREA_SOURCES: tuple[tuple[str, str], ...] = (("analytics", nodes.SEARCH_CONSOLE),)


def _edge(source: str, target: str, kind: str) -> dict:
    return {"from": source, "to": target, "kind": kind}


def _job_edges(program: GrowthProgram) -> list[dict]:
    return [
        _edge(job, nodes.skill_id(kind), USES)
        for job, job_policy in nodes.job_policies(program).items()
        for kind in sorted(job_policy.kinds)
    ]


def _knowledge_edges() -> list[dict]:
    read = nodes.skill_id(ToolKind.READ)
    edges = []
    for area in AREAS:
        edges.append(_edge(read, nodes.area_id(area.key), READS))
        edges.append(_edge(nodes.SNAPSHOT, nodes.area_id(area.key), SUMMARISES))
    edges.extend(_edge(nodes.skill_id(kind), target, how) for kind, target, how in SKILL_LINKS)
    # A note the owner asks the agent to remember is filed under the part of the brand it is about.
    memory = nodes.skill_id(ToolKind.MEMORY)
    edges.extend(_edge(memory, nodes.brand_id(part[0]), WRITES) for part in nodes.BRAND_PARTS)
    # Drafts are written from the brand: its voice, positioning, audience and facts.
    draft = nodes.skill_id(ToolKind.DRAFT)
    edges.extend(_edge(draft, nodes.brand_id(part[0]), USES) for part in nodes.BRAND_PARTS)
    edges.extend(_edge(nodes.area_id(key), source, FROM) for key, source in AREA_SOURCES)
    return edges


def _app_edges(sources: list[dict]) -> list[dict]:
    apps = nodes.skill_id(ToolKind.APP)
    return [_edge(apps, node["id"], READS) for node in sources if node["id"].startswith("app:")]


def build(program: GrowthProgram) -> dict:
    scope = scope_for(program)
    notes = nodes.notes_for(program)
    core = nodes.core(program, scope, notes)
    sources = nodes.sources(program)
    items = [
        *nodes.jobs(program),
        *nodes.skills(),
        *nodes.brand(program, notes),
        *core,
        *nodes.knowledge(program, scope),
        *sources,
    ]
    known = {node["id"] for node in items}
    edges = [*_job_edges(program), *_knowledge_edges(), *_app_edges(sources)]
    return {
        "nodes": items,
        # A link to an item that is not on this brand's map (a kind with no tools) is dropped.
        "edges": [edge for edge in edges if edge["from"] in known and edge["to"] in known],
        "always_loaded": nodes.always_loaded(program, core, notes.kept),
    }
