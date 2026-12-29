"""
The one tool table for the Growth Agent, used by the chat and by scheduled runs.

Each ``Tool`` carries its name, kind, description, JSON schema and handler in one
place, so a tool can't exist without a kind and ``policy`` always knows what it
may change. Only names listed here can ever run: unknown names, invalid input
and handler crashes come back as a ``ToolResult`` failure, never an exception.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from ...models import CHANNELS, GrowthProgram
from ..chat import article_tools, insight_tools, read_tools, status_tools, write_tools
from . import (
    app_tools,
    ask_tools,
    dashboard_tools,
    integration_tools,
    memory_tools,
    outreach_tools,
    page_tools,
    plan_tools,
    report_tools,
    routine_tools,
    stats,
    web_tools,
)
from .results import Failure, ToolKind, ToolResult, nearest

logger = logging.getLogger("apps")
Handler = Callable[[GrowthProgram, dict], "dict | ToolResult"]
CRASH_MESSAGE = "The tool failed. Tell the owner and do not retry it."


@dataclass(frozen=True)
class Tool:
    name: str
    kind: ToolKind
    description: str
    parameters: dict
    handler: Handler
    # Turns a successful result's data into a headline for the owner; most tools have none.
    stat: Callable[[dict], str] | None = None

    def spec(self) -> dict:
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }


_NO_ARGS = {"type": "object", "properties": {}}
_TASK_IDS = {
    "type": "object",
    "properties": {"task_ids": {"type": "array", "items": {"type": "integer"}}},
    "required": ["task_ids"],
}
_CHANNEL = {
    "type": "object",
    "properties": {"channel": {"type": "string", "enum": list(CHANNELS)}},
    "required": ["channel"],
}


_ARTICLE = {
    "type": "object",
    "properties": {"article_id": {"type": "integer", "description": "The attached article's id"}},
    "required": ["article_id"],
}

TOOLS: tuple[Tool, ...] = (
    Tool(
        name="get_article",
        kind=ToolKind.READ,
        description=(
            "Read a Content Studio article attached to this chat: title, meta description, the text in "
            "Markdown and its review notes. Use it before editing or when the owner asks about the article."
        ),
        parameters=_ARTICLE,
        handler=article_tools.get_article,
    ),
    Tool(
        name="propose_article_edit",
        kind=ToolKind.DRAFT,
        description=(
            "Rewrite the attached Content Studio article as the owner asks (a precise instruction in your "
            "own words, e.g. 'Mention The3dprintingstore in the intro and shorten the meta description'). "
            "Saves a proposal the owner keeps or discards on the article page; the article is not changed "
            "until they keep it. Takes up to a minute."
        ),
        parameters={
            **_ARTICLE,
            "properties": {
                **_ARTICLE["properties"],
                "instruction": {"type": "string", "description": "What to change, under 1000 characters"},
            },
            "required": ["article_id", "instruction"],
        },
        handler=article_tools.propose_article_edit,
    ),
    Tool(
        name="get_overview",
        kind=ToolKind.READ,
        description=(
            "Start here for any status or 'how is it going' question: plan task counts by tactic and status, "
            "drafts waiting for the owner, sends with unknown outcome, outreach replies, guest-post sites, "
            "social score, and which tools are connected."
        ),
        parameters=_NO_ARGS,
        handler=status_tools.get_overview,
    ),
    Tool(
        name="read_dashboard",
        kind=ToolKind.READ,
        description=dashboard_tools.READ_DASHBOARD_DESCRIPTION,
        parameters=dashboard_tools.READ_DASHBOARD_PARAMETERS,
        handler=dashboard_tools.read_dashboard,
    ),
    Tool(
        name="read_page",
        kind=ToolKind.READ,
        description=page_tools.READ_PAGE_DESCRIPTION,
        parameters=page_tools.READ_PAGE_PARAMETERS,
        handler=page_tools.read_page,
    ),
    Tool(
        name="get_traffic",
        kind=ToolKind.READ,
        description=report_tools.TRAFFIC_DESCRIPTION,
        parameters=report_tools.TRAFFIC_PARAMETERS,
        handler=report_tools.get_traffic,
    ),
    Tool(
        name="get_search_performance",
        kind=ToolKind.READ,
        description=report_tools.SEARCH_DESCRIPTION,
        parameters=report_tools.SEARCH_PARAMETERS,
        handler=report_tools.get_search_performance,
    ),
    Tool(
        name="check_google_position",
        kind=ToolKind.READ,
        description=report_tools.POSITION_DESCRIPTION,
        parameters=report_tools.POSITION_PARAMETERS,
        handler=report_tools.check_google_position,
    ),
    Tool(
        name="get_approvals",
        kind=ToolKind.READ,
        description=(
            "Drafts waiting for the owner's approval (emails, articles, social posts) with a preview, and what "
            "happened to recent ones (sent, failed, rejected, outcome unknown)."
        ),
        parameters=_NO_ARGS,
        handler=status_tools.get_approvals,
    ),
    Tool(
        name="get_outreach",
        kind=ToolKind.READ,
        description=(
            "Outreach email threads: which sites replied, opted out, are waiting, and upcoming follow-ups."
        ),
        parameters=_NO_ARGS,
        handler=status_tools.get_outreach,
    ),
    Tool(
        name="get_guest_posts",
        kind=ToolKind.READ,
        description=(
            "Sites that invite guest articles, found by the agent: why each was picked and its stage."
        ),
        parameters=_NO_ARGS,
        handler=status_tools.get_guest_posts,
    ),
    Tool(
        name="get_competitor_tracking",
        kind=ToolKind.READ,
        description=(
            "The brand vs its top competitors, this week vs last: share of AI answers mentioning each (GEO), "
            "keywords in Google's top 10 and each tracked keyword's position (SEO), and what the internet "
            "said about each this week (news, blogs, Reddit) with sentiment. Use for 'how are my competitors "
            "doing', 'who ranks for X', 'what are people saying about us', 'are we improving'."
        ),
        parameters=_NO_ARGS,
        handler=insight_tools.get_competitor_tracking,
    ),
    Tool(
        name="get_keywords",
        kind=ToolKind.READ,
        description=(
            "Keyword data: keywords the brand ranks for, keywords competitors win where the brand doesn't "
            "(with monthly searches), and the brand's top Search Console queries."
        ),
        parameters=_NO_ARGS,
        handler=insight_tools.get_keywords,
    ),
    Tool(
        name="get_prompt_presence",
        kind=ToolKind.READ,
        description=(
            "For each prompt the brand tracks, where it is being discussed: top Google links, Reddit threads "
            "and their subreddits, LinkedIn posts and X posts, and on which of these the brand already appears."
        ),
        parameters=_NO_ARGS,
        handler=insight_tools.get_prompt_presence,
    ),
    Tool(
        name="get_site_health",
        kind=ToolKind.READ,
        description=(
            "The daily site check (up or down, noindex, robots.txt blocking Google or AI bots, sitemap, homepage "
            "title), anything that changed on the site in the last 30 days including Google clicks drops, and the "
            "latest technical checks (GPTBot, PerplexityBot and ClaudeBot allowed in robots.txt; sitemap found, "
            "broken URLs, redirects, freshness), each passed, failed or unknown."
        ),
        parameters=_NO_ARGS,
        handler=insight_tools.get_site_health,
    ),
    Tool(
        name="check_ranks_now",
        kind=ToolKind.CHECK,
        description=(
            "Start a check of Google positions and AI Overview citations for the tracked keywords (once a day)."
        ),
        parameters=_NO_ARGS,
        handler=insight_tools.check_ranks_now,
    ),
    Tool(
        name="refresh_keywords_now",
        kind=ToolKind.CHECK,
        description=("Start a fresh read of the brand's keywords and competitor keyword gaps (once a day)."),
        parameters=_NO_ARGS,
        handler=insight_tools.refresh_keywords_now,
    ),
    Tool(
        name="get_connections",
        kind=ToolKind.READ,
        description=(
            "Which outside tools are connected (Gmail, Hunter, Apollo, Buffer, Search Console, Bing, "
            "WordPress/GitHub publishing), what each enables, and where to connect it."
        ),
        parameters=_NO_ARGS,
        handler=status_tools.get_connections,
    ),
    Tool(
        name="get_positioning",
        kind=ToolKind.READ,
        description=(
            "Where the brand stands in AI answers: visibility per engine, cited gap sites, lost prompts, "
            "brands AI recommends instead, missing topics."
        ),
        parameters=_NO_ARGS,
        handler=read_tools.get_positioning,
        stat=stats.positioning,
    ),
    Tool(
        name="get_plan",
        kind=ToolKind.READ,
        description=("The active month plan with every task (id, week, channel, status)."),
        parameters=_NO_ARGS,
        handler=read_tools.get_plan,
    ),
    Tool(
        name="get_progress",
        kind=ToolKind.READ,
        description=("Weekly visibility snapshots vs baseline and goal."),
        parameters=_NO_ARGS,
        handler=read_tools.get_progress,
    ),
    Tool(
        name="get_activity",
        kind=ToolKind.READ,
        description=("What the agent recently did, with outcomes and reasons."),
        parameters=_NO_ARGS,
        handler=read_tools.get_activity,
    ),
    Tool(
        name="get_indexing",
        kind=ToolKind.READ,
        description=(
            "Google indexing (pages on Google, reasons, pages to request), weekly Bing sending, and the "
            "brand's articles on signalor.ai's satellite sites (planned topics, published, on Google or not)."
        ),
        parameters=_NO_ARGS,
        handler=read_tools.get_indexing,
    ),
    Tool(
        name="get_social",
        kind=ToolKind.READ,
        description=(
            "The brand's social presence score: per platform (LinkedIn, X, YouTube, Instagram, Reddit) and "
            "overall, what each is based on, what isn't measured, and the change since last week."
        ),
        parameters=_NO_ARGS,
        handler=read_tools.get_social,
    ),
    Tool(
        name="search_brand_knowledge",
        kind=ToolKind.READ,
        description=("Search the brand's own site content for facts."),
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler=read_tools.search_brand_knowledge,
    ),
    Tool(
        name="skip_tasks",
        kind=ToolKind.EDIT,
        description=("Skip planned tasks by id."),
        parameters=_TASK_IDS,
        handler=write_tools.skip_tasks,
    ),
    Tool(
        name="restore_tasks",
        kind=ToolKind.EDIT,
        description=("Restore skipped tasks by id."),
        parameters=_TASK_IDS,
        handler=write_tools.restore_tasks,
    ),
    Tool(
        name="skip_channel",
        kind=ToolKind.CONTROL,
        description=(
            "Skip every task of one kind of work for the rest of this month. Only when the owner clearly "
            "means all of it ('stop all outreach', 'no more social posts'). If they mean one task ('the "
            "outreach one', 'that email'), use skip_tasks, and if several tasks could be the one they "
            "mean, call ask_owner first."
        ),
        parameters=_CHANNEL,
        handler=write_tools.skip_channel,
    ),
    Tool(
        name="restore_channel",
        kind=ToolKind.CONTROL,
        description=("Restore every skipped task in one channel."),
        parameters=_CHANNEL,
        handler=write_tools.restore_channel,
    ),
    Tool(
        name="move_task",
        kind=ToolKind.EDIT,
        description=("Move one planned task to another week of the month (1-4)."),
        parameters={
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "week": {"type": "integer", "minimum": 1, "maximum": 4},
            },
            "required": ["task_id", "week"],
        },
        handler=write_tools.move_task,
    ),
    Tool(
        name="find_guest_sites",
        kind=ToolKind.CHECK,
        description=("Search for more sites that invite guest articles now (max every 6 hours)."),
        parameters=_NO_ARGS,
        handler=write_tools.find_guest_sites,
    ),
    Tool(
        name="check_social_now",
        kind=ToolKind.CHECK,
        description=("Re-measure the social presence score now (max every 6 hours)."),
        parameters=_NO_ARGS,
        handler=write_tools.check_social_now,
    ),
    Tool(
        name="check_indexing_now",
        kind=ToolKind.CHECK,
        description=("Run a Google Search Console indexing check now."),
        parameters=_NO_ARGS,
        handler=write_tools.check_indexing_now,
    ),
    Tool(
        name="pause_program",
        kind=ToolKind.CONTROL,
        description=("Pause all autonomous work for this brand."),
        parameters=_NO_ARGS,
        handler=write_tools.pause_program,
    ),
    Tool(
        name="resume_program",
        kind=ToolKind.CONTROL,
        description=("Resume autonomous work after a pause."),
        parameters=_NO_ARGS,
        handler=write_tools.resume_program,
    ),
    Tool(
        name="set_uplift_target",
        kind=ToolKind.CONTROL,
        description=("Change the monthly AI-visibility goal, in percentage points above the baseline."),
        parameters={"type": "object", "properties": {"points": {"type": "integer"}}, "required": ["points"]},
        handler=write_tools.set_uplift_target,
    ),
    Tool(
        name="list_connected_apps",
        kind=ToolKind.APP,
        description=app_tools.LIST_APPS_DESCRIPTION,
        parameters=_NO_ARGS,
        handler=app_tools.list_connected_apps,
    ),
    Tool(
        name="find_app_actions",
        kind=ToolKind.APP,
        description=app_tools.FIND_ACTIONS_DESCRIPTION,
        parameters=app_tools.FIND_ACTIONS_PARAMETERS,
        handler=app_tools.find_app_actions,
    ),
    Tool(
        name="read_from_app",
        kind=ToolKind.APP,
        description=app_tools.READ_DESCRIPTION,
        parameters=app_tools.READ_PARAMETERS,
        handler=app_tools.read_from_app,
    ),
    Tool(
        name="propose_app_write",
        kind=ToolKind.APP,
        description=app_tools.PROPOSE_DESCRIPTION,
        parameters=app_tools.PROPOSE_PARAMETERS,
        handler=app_tools.propose_app_write,
    ),
    Tool(
        name="get_app_writes",
        kind=ToolKind.APP,
        description=app_tools.WRITES_DESCRIPTION,
        parameters=_NO_ARGS,
        handler=app_tools.get_app_writes,
    ),
    Tool(
        name="search_web",
        kind=ToolKind.WEB,
        description=web_tools.SEARCH_WEB_DESCRIPTION,
        parameters=web_tools.SEARCH_WEB_PARAMETERS,
        handler=web_tools.search_web,
    ),
    Tool(
        name="draft_outreach",
        kind=ToolKind.DRAFT,
        description=outreach_tools.DRAFT_OUTREACH_DESCRIPTION,
        parameters=outreach_tools.DRAFT_OUTREACH_PARAMETERS,
        handler=outreach_tools.draft_outreach,
        stat=outreach_tools.stat,
    ),
    Tool(
        name="add_calendar_task",
        kind=ToolKind.PLAN,
        description=plan_tools.ADD_TASK_DESCRIPTION,
        parameters=plan_tools.ADD_TASK_PARAMETERS,
        handler=plan_tools.add_calendar_task,
    ),
    Tool(
        name="get_integrations",
        kind=ToolKind.READ,
        description=integration_tools.INTEGRATIONS_DESCRIPTION,
        parameters=_NO_ARGS,
        handler=integration_tools.get_integrations,
    ),
    Tool(
        name="get_store_data",
        kind=ToolKind.READ,
        description=integration_tools.STORE_DESCRIPTION,
        parameters=_NO_ARGS,
        handler=integration_tools.get_store_data,
    ),
    Tool(
        name="ask_owner",
        kind=ToolKind.ASK,
        description=ask_tools.ASK_DESCRIPTION,
        parameters=ask_tools.ASK_PARAMETERS,
        handler=ask_tools.ask_owner,
    ),
    Tool(
        name="offer_connect",
        kind=ToolKind.ASK,
        description=ask_tools.CONNECT_DESCRIPTION,
        parameters=ask_tools.CONNECT_PARAMETERS,
        handler=ask_tools.offer_connect,
    ),
    Tool(
        name="show_shortcut",
        kind=ToolKind.ASK,
        description=ask_tools.SHORTCUT_DESCRIPTION,
        parameters=ask_tools.SHORTCUT_PARAMETERS,
        handler=ask_tools.show_shortcut,
    ),
    Tool(
        name="remember",
        kind=ToolKind.MEMORY,
        description=memory_tools.REMEMBER_DESCRIPTION,
        parameters=memory_tools.REMEMBER_PARAMETERS,
        handler=memory_tools.remember,
    ),
    Tool(
        name="forget",
        kind=ToolKind.MEMORY,
        description=memory_tools.FORGET_DESCRIPTION,
        parameters=memory_tools.FORGET_PARAMETERS,
        handler=memory_tools.forget,
    ),
    Tool(
        name="list_routines",
        kind=ToolKind.READ,
        description=routine_tools.LIST_DESCRIPTION,
        parameters=_NO_ARGS,
        handler=routine_tools.list_routines,
    ),
    Tool(
        name="create_routine",
        kind=ToolKind.CONTROL,
        description=routine_tools.CREATE_DESCRIPTION,
        parameters=routine_tools.CREATE_PARAMETERS,
        handler=routine_tools.create_routine,
    ),
    Tool(
        name="delete_routine",
        kind=ToolKind.CONTROL,
        description=routine_tools.DELETE_DESCRIPTION,
        parameters=routine_tools.DELETE_PARAMETERS,
        handler=routine_tools.delete_routine,
    ),
)

_BY_NAME: dict[str, Tool] = {tool.name: tool for tool in TOOLS}
assert len(_BY_NAME) == len(TOOLS), "tool names must be unique"


def get(name: str) -> Tool | None:
    return _BY_NAME.get(name)


def names() -> list[str]:
    return list(_BY_NAME)


def specs(allowed: Iterable[str]) -> list[dict]:
    """Schemas for the given tool names, in registry order."""
    wanted = set(allowed)
    return [tool.spec() for tool in TOOLS if tool.name in wanted]


def unknown(name: str, allowed: Iterable[str]) -> ToolResult:
    options = nearest(name, allowed)
    hint = f"Did you mean: {', '.join(options)}?" if options else "Use only the tools you were given."
    return ToolResult.fail(Failure.NOT_FOUND, f"Unknown tool {name}.", hint)


def call(program: GrowthProgram, tool: Tool, args: object) -> ToolResult:
    """Runs one tool. Never raises: a crash is logged and returned as a failure."""
    try:
        value = tool.handler(program, args if isinstance(args, dict) else {})
    except Exception:  # noqa: BLE001 - a broken tool must not break the turn or the run
        logger.exception("growth agent tool %s failed", tool.name)
        return ToolResult.fail(Failure.CRASHED, CRASH_MESSAGE)
    result = value if isinstance(value, ToolResult) else ToolResult.from_handler(value)
    if result.ok and tool.stat is not None and not result.stat:
        result = replace(result, stat=tool.stat(result.data))
    return result
