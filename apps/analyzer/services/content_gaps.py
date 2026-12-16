"""Content gaps: topics buyers ask AI engines about where the brand isn't named.

A tracked prompt is uncovered when it has answers in the last LOOKBACK_DAYS and
none of them mentions the brand. Uncovered prompts are grouped into a few topics
(one page could answer each topic), so the Content page can draft one page per
topic instead of one per prompt. Prompts already in a drafted or dismissed gap
are left out, so refreshing doesn't bring back work the person already handled.
"""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from pydantic import BaseModel, Field

from core.llm.structured import ask_structured

from ..models import AnalysisRun, ContentGap, PromptResult, PromptTrack

PURPOSE = "content-gap-topics"
LOOKBACK_DAYS = 30
MAX_PROMPTS = 80
MAX_TOPICS = 8
TOPIC_MAX_CHARS = 200


class GapError(Exception):
    """A reason gaps can't be built, worded for the person."""


class Topic(BaseModel):
    name: str = Field(description="Short topic name a page could be about, e.g. 'Boutique hotels near BKC'")
    prompts: list[int] = Field(description="Indexes of the prompts that belong to this topic")


class TopicPlan(BaseModel):
    topics: list[Topic] = Field(default_factory=list)


def uncovered_prompts(run: AnalysisRun, *, now=None) -> list[dict]:
    """[{id, text, volume}] (highest volume first) for the run's live tracked prompts that recent answers never name the brand in."""
    since = (now or timezone.now()) - timedelta(days=LOOKBACK_DAYS)
    recent = PromptResult.objects.filter(prompt_track=OuterRef("pk"), checked_at__gte=since)
    tracks = (
        PromptTrack.objects.filter(analysis_run=run, deleted_at__isnull=True)
        .annotate(answered=Exists(recent), named=Exists(recent.filter(brand_mentioned=True)))
        .filter(answered=True, named=False)
        .order_by("-search_volume", "id")
    )
    return [{"id": t.id, "text": t.prompt_text, "volume": t.search_volume} for t in tracks[:MAX_PROMPTS]]


def _handled_prompt_ids(run: AnalysisRun) -> set[int]:
    handled = ContentGap.objects.filter(organization_id=run.organization_id).exclude(
        status=ContentGap.Status.OPEN
    )
    return {p["id"] for gap in handled for p in gap.prompts if isinstance(p, dict) and "id" in p}


def group_into_topics(prompts: list[dict]) -> list[dict]:
    """[{topic, prompts}] — every prompt in exactly one topic; nothing invented."""
    listed = "\n".join(f"[{i}] {p['text']}" for i, p in enumerate(prompts))
    plan = ask_structured(
        "These are questions buyers ask AI engines where the brand is never mentioned.\n"
        f"Group them into at most {MAX_TOPICS} topics, where one web page could answer every question in a "
        "topic. Name each topic in a few plain words. Use each index at most once.\n\n"
        f"QUESTIONS:\n{listed}",
        TopicPlan,
        tier="medium",
        max_tokens=1500,
        purpose=PURPOSE,
    )
    if plan is None:
        raise GapError("Couldn't group the prompts into topics right now. Try again.")
    used: set[int] = set()
    groups = []
    for topic in plan.topics[:MAX_TOPICS]:
        members = []
        for i in topic.prompts:
            if 0 <= i < len(prompts) and i not in used:
                used.add(i)
                members.append(prompts[i])
        name = " ".join(topic.name.split())[:TOPIC_MAX_CHARS]
        if members and name:
            groups.append({"topic": name, "prompts": members})
    leftovers = [p for i, p in enumerate(prompts) if i not in used]
    if leftovers:
        groups.append({"topic": "Other questions", "prompts": leftovers})
    return groups


def refresh_gaps(run: AnalysisRun) -> list[ContentGap]:
    """Rebuild the brand's open gaps from its latest uncovered prompts."""
    handled = _handled_prompt_ids(run)
    prompts = [p for p in uncovered_prompts(run) if p["id"] not in handled]
    groups = group_into_topics(prompts) if prompts else []
    with transaction.atomic():
        ContentGap.objects.filter(organization_id=run.organization_id, status=ContentGap.Status.OPEN).delete()
        return [
            ContentGap.objects.create(
                organization_id=run.organization_id, analysis_run=run, topic=g["topic"], prompts=g["prompts"]
            )
            for g in groups
        ]
