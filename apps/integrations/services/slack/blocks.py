"""AnalysisRun -> Slack Block Kit.

Pure: no Django ORM writes, no network, no settings lookups beyond the values
passed in. That keeps the message layout unit-testable without a workspace, and
means a formatting change can never break the delivery path.
"""

from __future__ import annotations

# Slack renders at most 50 blocks; we stay far below, but the task list is the
# one unbounded input so it is capped explicitly.
MAX_TASKS_SHOWN = 5


def _visibility_line(visibility: float | None) -> str:
    """AI visibility (share of AI answers naming the brand); the GEO score is retired."""
    if visibility is None:
        return "AI visibility not measured yet"
    return f"*{visibility:.1f}%* AI visibility"


def _trend(delta: float | None) -> str:
    """ "+1.2 pts since last run" - omitted entirely when there is no prior run."""
    if delta is None:
        return ""
    if delta > 0:
        return f"  :arrow_upper_right: +{delta:.1f} pts since last run"
    if delta < 0:
        return f"  :arrow_lower_right: {delta:.1f} pts since last run"
    return "  no change since last run"


def _task_line(task: dict) -> str:
    """One task as a bullet. ``task`` is a plain dict so this stays ORM-free."""
    title = (task.get("title") or "Untitled task").strip()
    signal = (task.get("signal") or "").strip()
    priority = (task.get("priority") or "").strip().title()
    suffix = " · ".join(p for p in (priority, signal) if p)
    return f"• *{title}*{f'  _{suffix}_' if suffix else ''}"


def analysis_complete_blocks(
    *,
    brand: str,
    url: str,
    visibility: float | None,
    delta: float | None,
    tasks: list[dict],
    dashboard_url: str,
) -> list[dict]:
    """The message posted when a run finishes.

    ``tasks`` are dicts (title/signal/priority), not model instances, so the
    caller decides what to surface and this module never touches the database.
    """
    blocks: list[dict] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"GEO analysis complete — {brand}"},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (f"{_visibility_line(visibility)}{_trend(delta)}\n<{url}|{url}>"),
            },
        },
    ]

    if tasks:
        shown = tasks[:MAX_TASKS_SHOWN]
        more = len(tasks) - len(shown)
        lines = "\n".join(_task_line(t) for t in shown)
        if more > 0:
            lines += f"\n_and {more} more_"
        blocks.append({"type": "divider"})
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Top actions*\n{lines}"},
            }
        )

    blocks.append(
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "View full report"},
                    "url": dashboard_url,
                    "style": "primary",
                }
            ],
        }
    )
    return blocks


def _escape(text: str) -> str:
    """Slack treats <, > and & as markup (links, @channel pings); titles are free text."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def deliverable_shared_blocks(*, brand: str, title: str, client_part: str, plan_url: str) -> list[dict]:
    """The message posted when an agency shares a Plan deliverable with the client."""
    lines = [f"*{_escape(title.strip())}*"]
    if client_part.strip():
        lines.append(f"What we need from you: {_escape(client_part.strip())}")
    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"New deliverable for {brand}"},
        },
        {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)}},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Open the plan"},
                    "url": plan_url,
                    "style": "primary",
                }
            ],
        },
    ]
