"""
Tools that put something the owner can act on under the chat reply: a question
with choices, a connect button, a shortcut to a screen.

They change nothing and are chat only (``ToolKind.ASK`` is in no run policy).
The card is built here from fixed tables (``owner_prompts``); the model only
picks a key, so it can't invent a tool or a screen.
"""

from __future__ import annotations

from ...models import GrowthProgram
from ..connectors import service
from ..outreach.mailbox import gmail_integration
from . import owner_prompts
from .results import Failure, ToolResult, nearest

ASK_DESCRIPTION = (
    "Ask the owner one question with 2 to 4 short choices, shown as buttons under your reply. Use it "
    "when their request could mean different things, or you need one decision before a change "
    "(which channel, which competitor, which draft). Each option is a full answer they could have typed, "
    'e.g. "Pause outreach only". Call it once, then end your reply with the same question in one line; '
    "do not also list the options in the reply."
)
ASK_PARAMETERS = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "One short question."},
        "options": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": owner_prompts.MIN_OPTIONS,
            "maxItems": owner_prompts.MAX_OPTIONS,
        },
    },
    "required": ["question", "options"],
}
CONNECT_DESCRIPTION = (
    "Show a Connect button under your reply for one tool the brand has not connected, when the work "
    "the owner asked for needs it (emails can't send without Gmail; a Notion page can't be read "
    "without Notion). Say in the reply why it is needed; do not describe where to click."
)
CONNECT_PARAMETERS = {
    "type": "object",
    "properties": {
        "tool": {"type": "string", "enum": owner_prompts.tool_keys()},
        "reason": {"type": "string", "description": "One short sentence: what connecting it unlocks."},
    },
    "required": ["tool"],
}
SHORTCUT_DESCRIPTION = (
    "Show a button under your reply that opens one screen, when the owner's next step is there "
    "(drafts to approve, a missing brand profile, a report to read). Use it instead of describing "
    "where the screen is. At most two per reply."
)
SHORTCUT_PARAMETERS = {
    "type": "object",
    "properties": {
        "place": {"type": "string", "enum": list(owner_prompts.PLACES)},
        "reason": {"type": "string", "description": "One short sentence: what to do there."},
    },
    "required": ["place"],
}
ALREADY_CONNECTED = "{name} is already connected. Use it; do not ask the owner to connect it."


def ask_owner(_program: GrowthProgram, args: dict) -> ToolResult:
    text = owner_prompts.clip(args.get("question"))
    raw = args.get("options") if isinstance(args.get("options"), list) else []
    options = [o for o in (owner_prompts.clip(o, owner_prompts.MAX_OPTION_CHARS) for o in raw) if o]
    options = list(dict.fromkeys(options))[: owner_prompts.MAX_OPTIONS]
    if not text or len(options) < owner_prompts.MIN_OPTIONS:
        return ToolResult.fail(Failure.INVALID, "Give a question and 2 to 4 different options.")
    return ToolResult(
        data={"shown": True, "next": "End your reply with the question. Wait for the owner's choice."},
        prompt=owner_prompts.question(text, options),
    )


def _is_connected(program: GrowthProgram, key: str) -> bool:
    if key in owner_prompts.APPS:
        return key in {slug for slug, _name in service.connected_names(program.organization)}
    if key == "gmail":
        return gmail_integration(program.organization) is not None
    return False


def offer_connect(program: GrowthProgram, args: dict) -> ToolResult:
    key = str(args.get("tool", "")).strip().lower()
    prompt = owner_prompts.connect(key, owner_prompts.clip(args.get("reason")))
    if prompt is None:
        close = nearest(key, owner_prompts.tool_keys())
        return ToolResult.fail(
            Failure.NOT_FOUND, "That is not a tool Signalor connects.", f"Closest: {close}"
        )
    if _is_connected(program, key):
        return ToolResult.fail(Failure.INVALID, ALREADY_CONNECTED.format(name=prompt["name"]))
    return ToolResult(data={"shown": True, "tool": prompt["name"]}, prompt=prompt)


def show_shortcut(_program: GrowthProgram, args: dict) -> ToolResult:
    key = str(args.get("place", "")).strip().lower()
    prompt = owner_prompts.shortcut(key, owner_prompts.clip(args.get("reason")))
    if prompt is None:
        close = nearest(key, owner_prompts.PLACES)
        return ToolResult.fail(Failure.NOT_FOUND, "That is not a screen in Signalor.", f"Closest: {close}")
    return ToolResult(data={"shown": True, "screen": prompt["label"]}, prompt=prompt)
