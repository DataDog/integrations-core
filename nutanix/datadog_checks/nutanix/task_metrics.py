# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Group the Prism Central tasks that are running or queued right now into per-cluster, per-operation gauges."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

# Prism Central task status -> the `<state>` in `nutanix.task.<state>`.
ACTIVE_STATES = {"RUNNING": "running", "QUEUED": "queued"}

# `status` is an enum, so the filter needs the typed literal. A plain 'RUNNING' is rejected with HTTP 400.
ACTIVE_TASKS_FILTER = " or ".join(f"status eq Prism.Config.TaskStatus'{status}'" for status in ACTIVE_STATES)

# Fields an age is measured from, in order of preference.
AGE_FIELDS = {"running": ("startedTime", "createdTime"), "queued": ("createdTime",)}


@dataclass(frozen=True)
class TaskSeries:
    """One gauge series. A `None` cluster or operation means that tag is left off."""

    state: str
    cluster: str | None
    operation: str | None


@dataclass
class TaskSeriesStats:
    count: int = 0
    max_age: float | None = None


def aggregate_active_tasks(
    tasks: Iterable[dict], cluster_names: Mapping[str, str], now: datetime
) -> dict[TaskSeries, TaskSeriesStats]:
    """Count running and queued tasks and find the oldest age for each cluster and operation.

    Tasks in any other state are ignored, in case the server does not apply the status filter.
    A task counts once under each known cluster name it lists, or under no cluster when none
    of its cluster IDs are known. A task without a usable timestamp is counted but not aged.
    Ages in the future, caused by clock drift between the Agent and Prism Central, are clamped to 0.
    """
    stats: dict[TaskSeries, TaskSeriesStats] = {}
    for task in tasks:
        state = ACTIVE_STATES.get(task.get("status"))
        if state is None:
            continue
        age = _age_seconds(task, AGE_FIELDS[state], now)
        operation = task.get("operation") or None
        clusters = {name for cluster_id in task.get("clusterExtIds") or [] if (name := cluster_names.get(cluster_id))}
        for cluster in clusters or {None}:
            entry = stats.setdefault(TaskSeries(state, cluster, operation), TaskSeriesStats())
            entry.count += 1
            if age is not None and (entry.max_age is None or age > entry.max_age):
                entry.max_age = age
    return stats


def _age_seconds(task: dict, fields: tuple[str, ...], now: datetime) -> float | None:
    # A missing, malformed or timezone-less value falls through to the next field.
    for field in fields:
        try:
            return max(0.0, (now - datetime.fromisoformat(task[field])).total_seconds())
        except (KeyError, TypeError, ValueError):
            continue
    return None
