"""
Writing to a brand's connected apps, behind the owner's approval.

``propose`` records what the agent wants to do. ``approve`` is the only path that calls
the provider with an action that changes data, and it does so once: the row is claimed
(``pending`` to ``running``) under a lock before the call, so a second approval, a
double click or a retried request finds nothing left to run. If the provider cannot be
reached mid-call the outcome is not known, and it is recorded as ``unknown`` and never
retried here: the owner checks the app.

Everything is scoped to one brand: the provider user id comes from the organization,
and a write id from another brand is simply not found.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from django.db import transaction
from django.utils import timezone

from ...models import GrowthProgram
from ...models_apps import SUMMARY_CHARS, AppWrite
from . import schema, service
from .provider import (
    UNREACHABLE,
    ActionInfo,
    ConnectorError,
    ConnectorProvider,
    NotConnected,
    configured,
    valid_slug,
)

MAX_PENDING = 10
MAX_ARGUMENT_CHARS = 20_000
MIN_SUMMARY_CHARS = 8
RESULT_CHARS = 1500
ERROR_CHARS = 300
RECENT = 10
SCHEMA_CHARS = 5000
BAD_ARGUMENTS = (
    "The arguments do not fit this action: {errors}. Fix them and propose it again. "
    "The action takes: {schema}"
)
NOT_KNOWN = (
    "The app could not be reached while this was being written, so it may or may not have gone "
    "through. Check the app before trying again."
)


class WriteRefused(Exception):
    """The change can't be proposed or decided; the text is safe to show the owner and the model."""


def payload_hash(action: str, arguments: dict[str, Any]) -> str:
    body = json.dumps({"action": action, "arguments": arguments}, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _provider(provider: ConnectorProvider | None) -> ConnectorProvider:
    found = provider or configured()
    if found is None:
        raise WriteRefused(service.NOT_SET_UP)
    return found


def find_write_actions(
    program: GrowthProgram, toolkit: str, query: str, provider: ConnectorProvider | None = None
) -> list[ActionInfo]:
    """Actions of a connected app that change data: each needs the owner's approval to run."""
    provider = _provider(provider)
    slug = (valid_slug(toolkit) or "").lower()
    if slug not in service.connected_slugs(program.organization, provider):
        raise NotConnected(slug or str(toolkit))
    found = provider.actions(slug, query.strip()[:100])
    return [action for action in found if not action.read_only][: service.MAX_ACTIONS]


def _checked_action(program: GrowthProgram, action: str, provider: ConnectorProvider) -> ActionInfo:
    slug = valid_slug(action)
    info = provider.action(slug) if slug else None
    if info is None:
        raise WriteRefused("That action does not exist.")
    if info.read_only:
        raise WriteRefused("That action only reads. Use read_from_app for it; it needs no approval.")
    if info.toolkit not in service.connected_slugs(program.organization, provider):
        raise WriteRefused(f"{info.toolkit} is not connected for this brand.")
    return info


def _checked_text(arguments: object, summary: object) -> tuple[dict[str, Any], str]:
    if not isinstance(arguments, dict):
        raise WriteRefused("arguments must be an object with the action's arguments.")
    if len(json.dumps(arguments, default=str)) > MAX_ARGUMENT_CHARS:
        raise WriteRefused("That is too much to write in one change. Make it shorter or split it.")
    text = " ".join(str(summary or "").split())
    if not MIN_SUMMARY_CHARS <= len(text) <= SUMMARY_CHARS:
        raise WriteRefused(f"Say what will change, in {MIN_SUMMARY_CHARS} to {SUMMARY_CHARS} characters.")
    return arguments, text


def _check_arguments(info: ActionInfo, arguments: dict[str, Any]) -> None:
    """Refuses arguments the action would reject, with the action's full argument schema, so
    the model corrects them now instead of the owner approving a change the app then refuses."""
    if not isinstance(info.parameters, dict) or not info.parameters:
        return
    errors = schema.problems(arguments, info.parameters)
    if errors:
        shown = json.dumps(info.parameters, default=str)[:SCHEMA_CHARS]
        raise WriteRefused(BAD_ARGUMENTS.format(errors="; ".join(errors), schema=shown))


def propose(
    program: GrowthProgram,
    action: str,
    arguments: object,
    summary: object,
    provider: ConnectorProvider | None = None,
) -> AppWrite:
    """Records a change for the owner to approve. Writes nothing to the app."""
    provider = _provider(provider)
    args, text = _checked_text(arguments, summary)
    try:
        info = _checked_action(program, action, provider)
    except ConnectorError as exc:
        raise WriteRefused(str(exc)) from exc
    _check_arguments(info, args)
    with transaction.atomic():
        # Locks the program row so two proposals at once cannot both pass the count check.
        GrowthProgram.objects.select_for_update().get(pk=program.pk)
        if program.app_writes.filter(status=AppWrite.Status.PENDING).count() >= MAX_PENDING:
            raise WriteRefused(
                f"{MAX_PENDING} changes are already waiting for the owner. Ask them to decide those first."
            )
        return AppWrite.objects.create(
            program=program,
            toolkit=info.toolkit,
            action=info.slug,
            action_name=info.name[:200],
            arguments=args,
            summary=text,
            payload_hash=payload_hash(info.slug, args),
        )


def _claim(program: GrowthProgram, write_id: int, email: str, status: str) -> AppWrite:
    """Moves a pending change to ``status`` under a lock, or refuses. One caller wins."""
    with transaction.atomic():
        write = program.app_writes.select_for_update().filter(pk=write_id).first()
        if write is None:
            raise WriteRefused("That change was not found.")
        if write.status != AppWrite.Status.PENDING:
            raise WriteRefused(f"That change was already decided ({write.get_status_display().lower()}).")
        if write.payload_hash != payload_hash(write.action, write.arguments):
            raise WriteRefused(
                "That change no longer matches what was shown. Ask the agent to propose it again."
            )
        write.status = status
        write.decided_by_email = email
        write.decided_at = timezone.now()
        write.save(update_fields=["status", "decided_by_email", "decided_at", "updated_at"])
        return write


def _finish(write: AppWrite, status: str, *, result: str = "", error: str = "") -> AppWrite:
    write.status = status
    write.result_preview = result[:RESULT_CHARS]
    write.error = error[:ERROR_CHARS]
    write.save(update_fields=["status", "result_preview", "error", "updated_at"])
    return write


def approve(
    program: GrowthProgram, write_id: int, email: str, provider: ConnectorProvider | None = None
) -> AppWrite:
    """The owner approves one exact change: it is written once, and the outcome recorded."""
    provider = _provider(provider)
    write = _claim(program, write_id, email, AppWrite.Status.RUNNING)
    # The provider call is outside any transaction: it can be slow, and the claim above
    # already makes a second run impossible.
    try:
        _checked_action(program, write.action, provider)
        result = provider.execute(write.action, service.user_id_for(program.organization), write.arguments)
    except WriteRefused as exc:
        return _finish(write, AppWrite.Status.FAILED, error=str(exc))
    except ConnectorError as exc:
        if str(exc) == UNREACHABLE:
            return _finish(write, AppWrite.Status.UNKNOWN, error=NOT_KNOWN)
        return _finish(write, AppWrite.Status.FAILED, error=str(exc))
    return _finish(write, AppWrite.Status.DONE, result=json.dumps(result, default=str))


def reject(program: GrowthProgram, write_id: int, email: str) -> AppWrite:
    return _claim(program, write_id, email, AppWrite.Status.REJECTED)


# The names apps give the address of what they just created, the page itself before API addresses.
_LINK = re.compile(
    r'"(?:url|web_url|webViewLink|display_url|documentUrl|spreadsheetUrl|permalink|html_url)"'
    r'\s*:\s*"(https://[^"\s\\]{4,500})"'
)


def written_link(write: AppWrite) -> str:
    """Where the owner can open what an approved change created; "" when the app gave no address."""
    if write.status != AppWrite.Status.DONE:
        return ""
    found = _LINK.search(write.result_preview or "")
    return found.group(1) if found else ""


def recent_for_agent(program: GrowthProgram) -> list[dict[str, Any]]:
    """The latest proposed changes and how each ended, for the agent to read in chat. The
    result of a write is the app's own data, so only the link to what was written is kept
    from it; the error is kept so a refused change can be corrected and proposed again."""
    return [
        {
            "write_id": write.id,
            "app": write.toolkit,
            "action": write.action,
            "summary": write.summary,
            "status": write.get_status_display(),
            "link": written_link(write),
            "error": write.error,
            "arguments": write.arguments if write.status == AppWrite.Status.FAILED else None,
        }
        for write in listing(program)
    ]


def listing(program: GrowthProgram) -> list[AppWrite]:
    """What waits for the owner, then the latest decided changes."""
    pending = list(program.app_writes.filter(status=AppWrite.Status.PENDING))
    decided = list(program.app_writes.exclude(status=AppWrite.Status.PENDING)[:RECENT])
    return [*pending, *decided]
