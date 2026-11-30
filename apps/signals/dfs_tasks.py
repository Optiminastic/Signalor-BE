"""Shared helpers for DataForSEO task-based endpoints (task_post, then task_get),
used by Google Shopping checks and Reviews."""

from __future__ import annotations

from decimal import Decimal

import requests as http

from apps.integrations.services.dataforseo import DataForSEOError

READY, CREATED = 20000, 20100
IN_QUEUE = {40601, 40602}  # "Task Handed", "Task in Queue"
NO_RESULTS = {40102}  # "No Search Results": the source exists but has nothing to return
API_ERRORS = (DataForSEOError, http.RequestException, ValueError)


def first_task(body: dict) -> dict:
    return (body.get("tasks") or [{}])[0] or {}


def first_result(body: dict) -> dict:
    return (first_task(body).get("result") or [{}])[0] or {}


def task_cost(task: dict) -> Decimal:
    return Decimal(str(task.get("cost") or 0))


def body_cost(body: dict) -> Decimal:
    return sum((task_cost(t) for t in body.get("tasks") or []), Decimal(0))
