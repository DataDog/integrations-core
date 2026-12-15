# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from datetime import datetime

import pytest

from datadog_checks.nutanix.task_metrics import TaskSeries, aggregate_active_tasks

pytestmark = [pytest.mark.unit]

NOW = datetime.fromisoformat("2026-01-02T15:02:00.000000Z")

CLUSTER_A_ID = "00064715-c043-5d8f-ee4b-176ec875554d"
CLUSTER_B_ID = "aabbccdd-1111-2222-3333-444455556666"
CLUSTER_NAMES = {CLUSTER_A_ID: "datadog-nutanix-dev", CLUSTER_B_ID: "second-nutanix-cluster"}
UNKNOWN_CLUSTER_ID = "ffffffff-0000-0000-0000-000000000000"


def running_task(**overrides):
    task = {
        "status": "RUNNING",
        "operation": "update_vm_intentful",
        "clusterExtIds": [CLUSTER_A_ID],
        "createdTime": "2026-01-02T15:00:00.000000Z",
    }
    task.update(overrides)
    return task


@pytest.mark.parametrize(
    "overrides, expected_series",
    [
        pytest.param(
            {"clusterExtIds": []},
            [TaskSeries("running", None, "update_vm_intentful")],
            id="no-cluster",
        ),
        pytest.param(
            {"clusterExtIds": [UNKNOWN_CLUSTER_ID]},
            [TaskSeries("running", None, "update_vm_intentful")],
            id="only-unknown-cluster",
        ),
        pytest.param(
            {"clusterExtIds": [UNKNOWN_CLUSTER_ID, CLUSTER_A_ID]},
            [TaskSeries("running", "datadog-nutanix-dev", "update_vm_intentful")],
            id="unknown-and-known-cluster",
        ),
        pytest.param(
            {"operation": None},
            [TaskSeries("running", "datadog-nutanix-dev", None)],
            id="no-operation",
        ),
    ],
)
def test_aggregate_counts_tasks_with_missing_dimensions(overrides, expected_series):
    """A task without a usable cluster or operation is still counted, just without that tag.

    Catches: such tasks being dropped (stuck tasks go unseen) or counted under a bogus extra series.
    """
    stats = aggregate_active_tasks([running_task(**overrides)], CLUSTER_NAMES, NOW)

    assert list(stats) == expected_series
    assert stats[expected_series[0]].count == 1


@pytest.mark.parametrize(
    "overrides, expected_max_age",
    [
        pytest.param({"createdTime": None}, None, id="no-timestamps"),
        pytest.param({"createdTime": "not-a-time"}, None, id="malformed-timestamp"),
        pytest.param({"startedTime": "2026-01-02T15:05:00.000000Z"}, 0.0, id="clock-drift-clamped"),
    ],
)
def test_aggregate_age_edge_cases(overrides, expected_max_age):
    """A task with no usable time is counted but not aged; a start time in the future ages to 0.

    Catches: a bad timestamp crashing collection or hiding the task, and negative ages from clock drift.
    """
    stats = aggregate_active_tasks([running_task(**overrides)], CLUSTER_NAMES, NOW)

    series = stats[TaskSeries("running", "datadog-nutanix-dev", "update_vm_intentful")]
    assert series.count == 1
    assert series.max_age == expected_max_age
