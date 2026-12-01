"""Which job waits for which: the analysis job graph, as plain data.

    crawl ─┬─> prompts ──> engine:<each> ──┬─> score ──┐
           │                               │           ├─> rescore
           ├─> competitors ────────────────┼───────────┘
           └─> site_checks ──> site_findings ──> actions (also waits for the engines)

A dependency is *required* when the job cannot run without it succeeding (no
crawl, no prompts). Otherwise the job only waits for it to finish, successful or
not: one engine failing never blocks the score.
"""

from __future__ import annotations

from dataclasses import dataclass

ENGINE = "engine"  # one job per engine; key = engine name


@dataclass(frozen=True)
class Dep:
    kind: str
    required: bool = False


@dataclass(frozen=True)
class JobSpec:
    kind: str
    depends_on: tuple[Dep, ...]
    time_limit_sec: int  # the watchdog re-queues a job stuck past this


GRAPH: tuple[JobSpec, ...] = (
    JobSpec("crawl", (), 180),
    JobSpec("prompts", (Dep("crawl", required=True),), 120),
    JobSpec(ENGINE, (Dep("prompts", required=True),), 120),
    JobSpec("competitors", (Dep("crawl", required=True),), 180),
    JobSpec("score", (Dep(ENGINE),), 60),
    JobSpec("rescore", (Dep("score"), Dep("competitors")), 60),
    JobSpec("site_checks", (Dep("crawl", required=True),), 180),
    JobSpec("site_findings", (Dep("site_checks", required=True),), 300),
    JobSpec("actions", (Dep("site_findings"), Dep(ENGINE)), 180),
)
SPECS: dict[str, JobSpec] = {spec.kind: spec for spec in GRAPH}
