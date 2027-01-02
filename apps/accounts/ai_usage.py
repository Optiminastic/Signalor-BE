"""One account's AI usage in tokens: each day, each kind of work, each job.

Read from the per-call meter (``core.llm.usage``). Tokens only: what a call cost us
stays in the staff console. Not related to the wallet credits, which buy backlinks.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, time, timedelta

from django.apps import apps
from django.db.models import Count, Max, Min, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from .subscription_utils import QUOTA_WINDOW_DAYS

GROUPS = (
    ("agent", "Agent"),
    ("content", "Content & fixes"),
    ("analysis", "Analyses"),
    ("other", "Setup & other"),
)

# The meter's feature -> the group; anything else is read from the job's own name.
FEATURE_GROUPS = {
    "growth": "agent",
    "growth-run": "agent",
    "chat": "agent",
    "github": "agent",
    "fixes": "content",
    "blog": "content",
    "analysis": "analysis",
    "visibility": "analysis",
    "competitors": "analysis",
    "offsite": "analysis",
}

# Start of the job's internal name (lower case) -> (group, or "" to follow the feature; words
# for the owner). First match wins, so the longer names come first.
JOBS: tuple[tuple[str, str, str], ...] = (
    ("growth-chat-summary", "agent", "Chat memory"),
    ("growth-chat", "agent", "Chat replies"),
    ("geo chat", "agent", "Chat replies"),
    ("growth-run", "agent", "Agent runs"),
    ("growth-brand-safety", "agent", "Draft safety checks"),
    ("growth-brand-mentions", "agent", "Brand mention checks"),
    ("growth-guest-pitch", "agent", "Guest post pitches"),
    ("growth-outreach-pitch", "agent", "Outreach emails"),
    ("growth-owned-content", "agent", "Agent articles"),
    ("growth-positioning", "agent", "Brand positioning"),
    ("growth-rank-keywords", "agent", "Keyword ideas"),
    ("growth-social-post", "agent", "Social posts"),
    ("growth_business_profile", "agent", "Google Business Profile"),
    ("github", "agent", "GitHub fixes"),
    ("hardener", "agent", "GitHub fixes"),
    ("onboarding", "other", "Brand setup"),
    ("brand_profile", "other", "Brand setup"),
    ("brand_kit", "other", "Brand setup"),
    ("generate brand prompts", "other", "Prompt ideas"),
    ("prompt_head_keyword", "other", "Keyword ideas"),
    ("generate brand keywords", "other", "Keyword ideas"),
    ("content-article", "content", "Articles"),
    ("content-page-draft", "content", "Page drafts"),
    ("content-draft-coverage", "content", "Page drafts"),
    ("content-gap-topics", "content", "Content ideas"),
    ("content-llms-txt", "content", "llms.txt file"),
    ("content-page", "content", "Page improvements"),
    ("content-optimisation", "content", "Page improvements"),
    ("page-rewrites", "content", "Page titles and summaries"),
    ("blog_agent.topics", "content", "Content ideas"),
    ("actions.blog_automation.title_ideas", "content", "Content ideas"),
    ("blog", "content", "Blog posts"),
    ("actions.blog_automation", "content", "Blog posts"),
    ("task-enrich", "content", "Ready-made fixes"),
    ("geo meta fix", "content", "Ready-made fixes"),
    ("geo improvement", "content", "Ready-made fixes"),
    ("fix-meta", "content", "Ready-made fixes"),
    ("per-prompt schema", "content", "Ready-made fixes"),
    ("answer-gap faq", "content", "Ready-made fixes"),
    ("answer-block", "content", "Ready-made fixes"),
    ("wikipedia draft", "content", "Wikipedia drafts"),
    ("site audit: engine answer", "analysis", "AI answers collected"),
    ("site audit: read answer", "analysis", "Reading AI answers"),
    ("site audit: ", "other", "Prompt ideas"),
    ("prompt track", "analysis", "AI answers collected"),
    ("rank tracker", "analysis", "AI answers collected"),
    ("ai visibility probe", "analysis", "AI answers collected"),
    ("ai probe generation", "analysis", "AI answers collected"),
    ("answer_sentiment", "analysis", "Tone of AI answers"),
    ("ai brand perception", "analysis", "Tone of AI answers"),
    ("competitor", "analysis", "Competitor research"),
    ("leaderboard", "analysis", "Competitor research"),
    ("domain", "analysis", "Cited site research"),
    ("backlink_opportunities", "analysis", "Backlink ideas"),
    ("site_backlink_opportunities", "analysis", "Backlink ideas"),
    ("outreach benchmark", "analysis", "Backlink ideas"),
    ("reddit mentions", "analysis", "Reddit mentions"),
    ("overview_insights", "analysis", "Overview insights"),
    ("site understanding", "analysis", "Website review"),
    ("site-findings", "analysis", "Website review"),
    ("plain wording", "analysis", "Website review"),
    ("geo pillars", "analysis", "Website review"),
    ("entity disambiguation", "analysis", "Website review"),
)
OTHER_JOBS = {
    "agent": "Other agent work",
    "content": "Other content work",
    "analysis": "Other analysis work",
    "other": "Other AI work",
}
_REDO = re.compile(r"(\s*\((retry|repair)\))+$")


def _job(purpose: str, feature: str) -> tuple[str, str]:
    """(group, plain words) for one metered call. The Agent's own work stays the Agent's,
    whatever tool it used."""
    name = _REDO.sub("", (purpose or "").strip().lower())
    by_feature = FEATURE_GROUPS.get(feature, "")
    found = next(((group, label) for start, group, label in JOBS if name.startswith(start)), None)
    if found is None:
        group = by_feature or "other"
        return group, OTHER_JOBS[group]
    return (by_feature if by_feature == "agent" else found[0]), found[1]


def _rows(events, start: datetime):
    """Token sums per day and job name; a call that used no tokens is a failed try."""
    return (
        events.filter(created_at__gte=start)
        .annotate(day=TruncDate("created_at"))
        .values("day", "feature", "purpose")
        .annotate(
            tokens_in=Sum("prompt_tokens"),
            tokens_out=Sum("completion_tokens"),
            times=Count("id", filter=Q(prompt_tokens__gt=0) | Q(completion_tokens__gt=0)),
            last=Max("created_at"),
        )
        .order_by("day")
    )


def ai_usage_by_day(email: str) -> dict:
    """The account's tokens over the usage window; days without AI work are absent."""
    events = apps.get_model("admin_console", "AIUsageEvent").objects.order_by()
    today = timezone.now().date()
    first_day = today - timedelta(days=QUOTA_WINDOW_DAYS - 1)
    start = datetime.combine(first_day, time.min, tzinfo=timezone.get_current_timezone())
    jobs: dict[tuple, dict] = defaultdict(lambda: {"tokens_in": 0, "tokens_out": 0, "times": 0, "last": None})
    for row in _rows(events.filter(email=email.strip().lower()), start):
        if not row["times"]:
            continue
        group, label = _job(row["purpose"], row["feature"])
        job = jobs[(row["day"].isoformat(), group, label)]
        for key in ("tokens_in", "tokens_out", "times"):
            job[key] += row[key] or 0
        job["last"] = max(filter(None, (job["last"], row["last"])))
    metered_from = events.aggregate(first=Min("created_at"))["first"]
    return {
        "window_days": QUOTA_WINDOW_DAYS,
        "start": first_day.isoformat(),
        "end": today.isoformat(),
        # Set only when the meter started inside the window, so earlier days are unknown, not zero.
        "counted_since": metered_from.date().isoformat() if metered_from and metered_from > start else None,
        "groups": [{"key": key, "label": label} for key, label in GROUPS],
        "jobs": [
            {
                "date": day,
                "group": group,
                "label": label,
                "times": job["times"],
                "tokens_in": job["tokens_in"],
                "tokens_out": job["tokens_out"],
                "last_at": job["last"],
            }
            for (day, group, label), job in sorted(
                jobs.items(), key=lambda kv: (kv[0][0], -(kv[1]["tokens_in"] + kv[1]["tokens_out"]))
            )
        ],
    }
