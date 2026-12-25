"""
The items on the brain map, one builder per column.

Every builder takes the program, so nothing here can read another brand. The text of an
item is what the agent itself is given (the same functions build its prompt); it is
shortened to ``TEXT_CHARS`` so one long item cannot make the map slow to load.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta

from django.core.cache import cache
from django.db.models import Count, Max
from django.utils import timezone

from apps.organizations.models import BrandCorpusChunk
from apps.organizations.services.brand_context import approved_sections

from ...models import GrowthProgram
from ...models_memory import AgentMemory
from ..agent import policy, registry
from ..agent.results import ToolKind
from ..chat import status_tools
from ..connectors import service as connectors
from ..context import snapshot
from ..context.areas import AREAS, Area
from ..context.scope import BrandScope
from ..execution.brand import BRAND_BLOCK_CHARS, NO_BRAND_CONTEXT, brand_block
from ..memory import store as memory_store
from ..runs import recap
from ..runs.routines import RoutineSpec, ensure_routines, spec_of

OK = "ok"
EMPTY = "empty"
STALE = "stale"
OFF = "off"
NOT_CONNECTED = "not_connected"
UNAVAILABLE = "unavailable"
# The owner has a suggested note to accept or dismiss.
REVIEW = "review"

STALE_AFTER_DAYS = 30
TEXT_CHARS = 6000
AREAS_CACHE_SECONDS = snapshot.CACHE_SECONDS
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

ALWAYS_TOLD = "Every chat and run"
CHAT_JOB = "job:chat"
MEMORY = "core:memory"
SNAPSHOT = "core:snapshot"
WEBSITE = "knowledge:website"

# What each kind of tool is, in the owner's words. A kind missing here fails the test
# that walks the tool table, so a new kind cannot reach the map without a name.
SKILLS: dict[ToolKind, tuple[str, str]] = {
    ToolKind.READ: ("Read your data", "Reads the brand's data in Signalor. Changes nothing."),
    ToolKind.CHECK: ("Run a fresh check", "Starts a new check of ranks, keywords, indexing or social."),
    ToolKind.PLAN: ("Add work to the plan", "Adds new tasks to this month's plan."),
    ToolKind.APP: (
        "Use connected apps",
        "Reads the apps you connected, and proposes changes that run only after you approve. Chat only.",
    ),
    ToolKind.WEB: ("Search the web", "Reads the open web, only when you turn on Search."),
    ToolKind.DRAFT: ("Write drafts", "Writes drafts. Each one waits for your approval before it is sent."),
    ToolKind.EDIT: ("Change your tasks", "Skips, restores or moves tasks you already have."),
    ToolKind.CONTROL: ("Change settings", "Pauses or resumes the program and changes its targets."),
    ToolKind.MEMORY: ("Remember notes", "Saves or deletes a note you asked it to keep, in chat only."),
    ToolKind.ASK: (
        "Ask and point",
        "Shows you a question with choices, a Connect button or a shortcut under a reply. Changes nothing.",
    ),
}


def skill_id(kind: ToolKind) -> str:
    return f"skill:{kind.value}"


def job_id(key: str) -> str:
    return f"job:{key}"


def area_id(key: str) -> str:
    return f"area:{key}"


def _node(node_id: str, kind: str, title: str, description: str, **extra) -> dict:
    return {
        "id": node_id,
        "kind": kind,
        "title": title,
        "description": description,
        "group": "",
        "status": OK,
        "status_note": "",
        "updated": None,
        "text": "",
        "facts": [],
        "size": None,
        "link": None,
        **extra,
    }


def _fact(label: str, value: object) -> dict:
    return {"label": label, "value": str(value)}


def _clip(text: str) -> str:
    return text if len(text) <= TEXT_CHARS else text[: TEXT_CHARS - 3].rstrip() + "..."


def _is_stale(day: date | None) -> bool:
    return day is not None and (timezone.now().date() - day) > timedelta(days=STALE_AFTER_DAYS)


# -- Jobs -------------------------------------------------------------------------


def _last_run_fact(program: GrowthProgram, key: str) -> dict:
    run = recap.previous_run(program, key)
    if run is None or run.finished_at is None:
        return _fact("Last review", "Has not run yet")
    day = run.finished_at.strftime("%d %b %Y").lstrip("0")
    return _fact("Last review", f"{day}, {run.get_status_display().lower()}")


def _routine_node(program: GrowthProgram, spec: RoutineSpec, enabled: bool, weekday: int) -> dict:
    return _node(
        job_id(spec.key),
        "job",
        spec.title,
        "Runs on its own once a week, within a fixed budget.",
        group="Runs on its own",
        status=OK if enabled else OFF,
        status_note="" if enabled else "Switched off. Turn it on in Runs.",
        text=spec.goal,
        facts=[
            _fact("Day", WEEKDAYS[weekday % len(WEEKDAYS)]),
            _last_run_fact(program, spec.key),
            _fact("Most steps in a run", spec.budget.max_steps),
            _fact("Most spend in a run", f"${spec.budget.max_cost_usd:.2f}"),
        ],
        link={"type": "tab", "target": "runs"},
    )


def jobs(program: GrowthProgram) -> list[dict]:
    chat = _node(
        CHAT_JOB,
        "job",
        "Chat with you",
        "Answers your questions and does what you ask, when you ask.",
        group="When you ask",
    )
    routines = []
    for row in ensure_routines(program):
        spec = spec_of(row)
        if spec is not None:
            routines.append(_routine_node(program, spec, row.enabled, row.weekday))
    return [chat, *routines]


def job_policies(program: GrowthProgram) -> dict[str, policy.Policy]:
    """Which kinds of tool each job may use: the chat with Search on, each routine by its spec."""
    policies = {CHAT_JOB: policy.CHAT_WITH_SEARCH}
    for row in program.routines.all():
        spec = spec_of(row)
        if spec is not None:
            policies[job_id(spec.key)] = spec.policy
    return policies


# -- Skills -----------------------------------------------------------------------


def _first_sentence(text: str) -> str:
    return text.split(". ")[0].rstrip(".") + "."


def skills() -> list[dict]:
    by_kind: dict[ToolKind, list[registry.Tool]] = {}
    for name in registry.names():
        tool = registry.get(name)
        if tool is not None:
            by_kind.setdefault(tool.kind, []).append(tool)
    nodes = []
    for kind, tools in by_kind.items():
        title, description = SKILLS[kind]
        lines = [f"- {tool.name}: {_first_sentence(tool.description)}" for tool in tools]
        nodes.append(
            _node(
                skill_id(kind),
                "skill",
                title,
                description,
                group=f"{len(tools)} tool{'' if len(tools) == 1 else 's'}",
                text=_clip("\n".join(lines)),
            )
        )
    return nodes


# -- Always loaded ----------------------------------------------------------------


def area_summaries(program: GrowthProgram, scope: BrandScope) -> dict:
    """Each area's headline figures, kept as long as the snapshot is (they cost the same to build)."""
    key = f"growth:brain-areas:{program.organization_id}"
    cached = cache.get(key)
    if isinstance(cached, dict):
        return cached
    values = snapshot.summaries(scope)
    cache.set(key, values, AREAS_CACHE_SECONDS)
    return values


def _memory_node(notes: Notes) -> dict:
    """How the owner likes to work: the notes that are not about one part of the brand."""
    topic = AgentMemory.Topic.PREFERENCES
    mine = [note for note in notes.kept if note.topic == topic]
    status, status_note = _learning_status(bool(mine), _count(notes.waiting, topic), "preferences")
    return _node(
        MEMORY,
        "core",
        "Your preferences",
        "How you like the agent to work, kept in mind in every chat and run.",
        group=ALWAYS_TOLD,
        status=status,
        status_note=status_note,
        text="\n".join(f"- {note.text}" for note in mine),
        updated=max((note.updated_at.date() for note in mine), default=None),
        size={"used": len(notes.kept), "cap": memory_store.MAX_MEMORIES, "unit": "notes in all"},
        link={"type": "memory", "target": topic},
    )


def _snapshot_node(program: GrowthProgram, scope: BrandScope) -> dict:
    text = snapshot.text(program, area_summaries(program, scope))
    analysed = scope.run.created_at.date() if scope.run is not None else None
    return _node(
        SNAPSHOT,
        "core",
        "Dashboard snapshot",
        "One line of headline figures for each dashboard area, refreshed every few minutes.",
        group=ALWAYS_TOLD,
        status=OK if analysed else EMPTY,
        status_note="" if analysed else "No finished analysis yet, so most figures are missing.",
        text=_clip(text),
        updated=analysed,
        size={"used": len(text), "cap": snapshot.MAX_AREA_CHARS * len(AREAS), "unit": "characters"},
    )


@dataclass(frozen=True)
class Notes:
    """The brand's memory, read once for the whole map."""

    kept: list[AgentMemory]
    waiting: list[AgentMemory]


def notes_for(program: GrowthProgram) -> Notes:
    return Notes(kept=memory_store.list_for(program), waiting=memory_store.suggestions(program))


def core(program: GrowthProgram, scope: BrandScope, notes: Notes) -> list[dict]:
    return [_memory_node(notes), _snapshot_node(program, scope)]


def always_loaded(program: GrowthProgram, core_nodes: list[dict], kept: list[AgentMemory]) -> dict:
    """Characters every chat turn and run starts with (brand, notes, snapshot), against the most."""
    brand = brand_block(program.organization)
    notes = memory_store.render(kept)
    snapshot_size = next(node["size"] for node in core_nodes if node["id"] == SNAPSHOT)
    return {
        "used": len(brand) + len(notes) + snapshot_size["used"],
        "cap": BRAND_BLOCK_CHARS
        + memory_store.MAX_MEMORIES * AgentMemory._meta.get_field("text").max_length
        + snapshot_size["cap"],
    }


# -- The brand ---------------------------------------------------------------------

# The parts of the brand, in the order of the brand card: (topic, the card's section title, what it is).
BRAND_PARTS: tuple[tuple[str, str, str], ...] = (
    (
        AgentMemory.Topic.IDENTITY,
        "Identity",
        "Who the brand is: name, website, industry and a short summary.",
    ),
    (AgentMemory.Topic.FACTS, "Verified facts", "Checked facts: country, currencies, shipping, contact."),
    (
        AgentMemory.Topic.POSITIONING,
        "Positioning",
        "What the brand offers, to whom, and why it is different.",
    ),
    (
        AgentMemory.Topic.AUDIENCE,
        "Audience",
        "Who the brand sells to, their markets and what they use it for.",
    ),
    (AgentMemory.Topic.VOICE, "Voice", "How the brand sounds: tone, style, what to do and what to avoid."),
    (AgentMemory.Topic.COMPETITORS, "Competitors", "Who the brand is compared with."),
)
FROM_PROFILE = "From the brand profile:"
FROM_OWNER = "Learned from you:"
BASIC = "brand:basic"


def brand_id(topic: str) -> str:
    return f"brand:{topic}"


def _count(notes: list[AgentMemory], topic: str) -> int:
    return sum(1 for note in notes if note.topic == topic)


def _learning_status(known: bool, waiting: int, what: str) -> tuple[str, str]:
    """A suggestion to review comes first: it is the one thing only the owner can do."""
    if waiting:
        return REVIEW, f"{waiting} suggested note{'' if waiting == 1 else 's'} to accept or dismiss."
    if not known:
        return EMPTY, f"The agent has not learned your {what} yet. Tell it in chat, or add a note here."
    return OK, ""


def _brand_text(body: str, notes: list[AgentMemory]) -> str:
    parts = []
    if body:
        parts.append(f"{FROM_PROFILE}\n{body}")
    if notes:
        parts.append("\n".join([FROM_OWNER, *(f"- {note.text}" for note in notes)]))
    return "\n\n".join(parts)


def _brand_node(part: tuple[str, str, str], body: str, notes: list[AgentMemory], waiting: int) -> dict:
    topic, title, description = part
    status, status_note = _learning_status(bool(body or notes), waiting, title.lower())
    return _node(
        brand_id(topic),
        "brand",
        title,
        description,
        group="Profile and your notes",
        status=status,
        status_note=status_note,
        text=_clip(_brand_text(body, notes)),
        updated=max((note.updated_at.date() for note in notes), default=None),
        facts=[_fact("Learned from you", f"{len(notes)} note{'' if len(notes) == 1 else 's'}")],
        link={"type": "memory", "target": topic},
    )


def _basic_node(program: GrowthProgram) -> dict | None:
    """Without an approved profile the agent still gets a basic card: shown, and flagged as unverified."""
    text = brand_block(program.organization)
    if text == NO_BRAND_CONTEXT:
        return None
    return _node(
        BASIC,
        "brand",
        "Basic brand details",
        "Unverified details from the latest analysis, used until the brand profile is approved.",
        group="From the latest analysis",
        status=EMPTY,
        status_note="The brand profile is not approved yet, so the agent works from basic details.",
        text=text,
        link={"type": "page", "target": "brand-profile"},
    )


def brand(program: GrowthProgram, notes: Notes) -> list[dict]:
    """One item per part of the brand: what the profile says, plus what the owner taught the agent."""
    sections = dict(approved_sections(program.organization))
    parts = [
        _brand_node(
            part,
            sections.get(part[1], ""),
            [note for note in notes.kept if note.topic == part[0]],
            _count(notes.waiting, part[0]),
        )
        for part in BRAND_PARTS
    ]
    basic = None if sections else _basic_node(program)
    return [*parts, *([basic] if basic else [])]


# -- Knowledge --------------------------------------------------------------------


def _area_status(area: Area, value: dict | str, analysed: date | None) -> tuple[str, str]:
    if value == snapshot.UNAVAILABLE:
        return UNAVAILABLE, "Could not be read just now."
    if isinstance(value, str):
        return EMPTY, value[:1].upper() + value[1:] + "."
    if area.needs_analysis and _is_stale(analysed):
        return STALE, f"The latest analysis is more than {STALE_AFTER_DAYS} days old."
    return OK, ""


def _area_node(area: Area, value: dict | str, analysed: date | None) -> dict:
    status, note = _area_status(area, value, analysed)
    figures = "" if isinstance(value, str) else json.dumps(value, default=str, indent=2)
    page = area.pages[0] if area.pages else ""
    return _node(
        area_id(area.key),
        "knowledge",
        area.title,
        area.covers[:1].upper() + area.covers[1:] + ".",
        group=area.where,
        status=status,
        status_note=note,
        text=_clip(figures),
        updated=analysed if area.needs_analysis else None,
        link={"type": "page", "target": "" if page == "overview" else page},
    )


def _website_node(program: GrowthProgram) -> dict:
    stats = BrandCorpusChunk.objects.filter(organization=program.organization, is_current=True).aggregate(
        passages=Count("id"), pages=Count("source_url", distinct=True), newest=Max("updated_at")
    )
    read = stats["newest"].date() if stats["newest"] else None
    status, note = OK, ""
    if not stats["passages"]:
        status, note = EMPTY, "Nothing read from the website yet. An analysis reads it."
    elif _is_stale(read):
        status, note = (
            STALE,
            f"Last read more than {STALE_AFTER_DAYS} days ago. Run an analysis to refresh it.",
        )
    return _node(
        WEBSITE,
        "knowledge",
        "Website knowledge",
        "Passages from the brand's own website, searched when the agent writes or checks a fact.",
        group="Searched when needed",
        status=status,
        status_note=note,
        updated=read,
        facts=[_fact("Pages read", stats["pages"]), _fact("Passages", stats["passages"])],
    )


def knowledge(program: GrowthProgram, scope: BrandScope) -> list[dict]:
    values = area_summaries(program, scope)
    analysed = scope.run.created_at.date() if scope.run is not None else None
    areas = [_area_node(area, values.get(area.key, snapshot.UNAVAILABLE), analysed) for area in AREAS]
    return [*areas, _website_node(program)]


# -- Connected tools --------------------------------------------------------------

GMAIL = "source:gmail"
FINDERS = "source:finders"
BUFFER = "source:buffer"
SEARCH_CONSOLE = "source:search_console"
PUBLISHING = "source:publishing"
TOOLS_LINK = {"type": "tools", "target": ""}
SEARCH_CONSOLE_NOTES = {
    "not_connected": "Not connected.",
    "no_property": "Connected, but no website property is chosen.",
    "failed": "The last check failed.",
}


def _source(node_id: str, title: str, description: str, connected: bool, note: str = "", **extra) -> dict:
    fields = {"link": TOOLS_LINK, **extra}
    return _node(
        node_id,
        "source",
        title,
        description,
        group="Outside tools",
        status=OK if connected else NOT_CONNECTED,
        status_note=note or ("" if connected else "Not connected."),
        **fields,
    )


def _built_in_sources(program: GrowthProgram) -> list[dict]:
    state = status_tools.get_connections(program, {})
    finders = state["contact_finders"]["connected"]
    console = state["search_console"]["status"]
    platform = state["publishing"]["platform"]
    mailbox = state["gmail"]["mailbox"]
    return [
        _source(
            GMAIL,
            "Gmail",
            "Sends outreach emails and guest post pitches, after you approve each one.",
            state["gmail"]["connected"],
            facts=[_fact("Mailbox", mailbox)] if mailbox else [],
        ),
        _source(
            FINDERS,
            "Contact finders",
            "Find the email address of an editor to write to.",
            any(finders.values()),
            facts=[_fact(label, "Connected" if on else "Not connected") for label, on in finders.items()],
        ),
        _source(
            BUFFER,
            "Buffer",
            "Approved social posts go to your Buffer queue.",
            bool(state["buffer"]["connected"]),
        ),
        _source(
            SEARCH_CONSOLE,
            "Google Search Console",
            "Shows which pages Google has indexed and the searches that bring visits.",
            console not in SEARCH_CONSOLE_NOTES,
            note=SEARCH_CONSOLE_NOTES.get(console, ""),
            link={"type": "page", "target": "analytics"},
        ),
        _source(
            PUBLISHING,
            "Website publishing",
            "Publishes approved answer pages to the brand's own site.",
            platform != "none",
            facts=[] if platform == "none" else [_fact("Platform", platform)],
        ),
    ]


def app_id(slug: str) -> str:
    return f"app:{slug}"


def sources(program: GrowthProgram) -> list[dict]:
    apps = [
        _source(app_id(slug), name, "An app you connected. The agent can read from it in chat.", True)
        for slug, name in connectors.connected_names(program.organization)
    ]
    return [*_built_in_sources(program), *apps]
