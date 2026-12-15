# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from datetime import datetime
from unittest import mock

import pytest

from datadog_checks.nutanix import NutanixCheck
from datadog_checks.nutanix.task_metrics import TaskSeries, aggregate_active_tasks

from .metrics import TASK_METRICS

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


BASE_TAGS = ["nutanix", "prism_central:10.0.0.197"]


def series_tags(cluster, operation):
    return BASE_TAGS + [f"ntnx_cluster_name:{cluster}", f"ntnx_task_operation:{operation}"]


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_metrics_per_cluster_and_operation(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get
):
    """Each cluster and operation gets a count and an oldest age for running and queued tasks.

    Catches: a wrong status filter (the mock only answers the typed form), finished tasks being counted,
    a multi-cluster task missing from one cluster, and a running task without startedTime going unaged.
    """
    get_current_datetime.return_value = NOW

    dd_run_check(NutanixCheck('nutanix', {}, [mock_instance]))

    dev, second = "datadog-nutanix-dev", "second-nutanix-cluster"
    expected = [
        ("running", dev, "update_vm_intentful", 2, 3600),
        ("queued", dev, "update_vm_intentful", 1, 300),
        ("running", dev, "kVmClone", 1, 600),
        ("running", dev, "EntitySnapshotRestore", 1, 1800),
        ("running", second, "EntitySnapshotRestore", 1, 1800),
    ]
    for state, cluster, operation, count, max_age in expected:
        tags = series_tags(cluster, operation)
        aggregator.assert_metric(f"nutanix.task.{state}", value=count, tags=tags, count=1)
        aggregator.assert_metric(f"nutanix.task.{state}.max_age", value=max_age, tags=tags, count=1)

    assert len(aggregator.metrics("nutanix.task.running")) == 4
    assert len(aggregator.metrics("nutanix.task.queued")) == 1


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_metrics_skipped_when_cluster_lookup_fails(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get, mocker
):
    """Without cluster names, task metrics are skipped instead of resubmitted untagged.

    Catches: one failed cluster API call sending a false 0 for every active series and creating untagged ones.
    """
    get_current_datetime.return_value = NOW
    check = NutanixCheck('nutanix', {}, [mock_instance])
    dd_run_check(check)

    mocker.patch.object(check.infrastructure_monitor, "_list_clusters", side_effect=Exception("cluster API down"))
    aggregator.reset()
    dd_run_check(check)

    for name in TASK_METRICS:
        aggregator.assert_metric(name, count=0)


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_metrics_follow_scope_filters_only(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get
):
    """Cluster, host and VM filters apply to task metrics; filters on task properties only shape task events.

    Catches: metrics leaking excluded clusters, and an event-noise filter such as status ^FAILED$
    silently turning the metrics off.
    """
    get_current_datetime.return_value = NOW
    instance = {
        **mock_instance,
        "resource_filters": [
            {
                "resource": "cluster",
                "property": "extId",
                "type": "exclude",
                "patterns": ["^aabbccdd-1111-2222-3333-444455556666$"],
            },
            {"resource": "task", "property": "status", "patterns": ["^FAILED$"]},
        ],
    }

    dd_run_check(NutanixCheck('nutanix', {}, [instance]))

    for cluster in ("datadog-nutanix-dev", "second-nutanix-cluster"):
        aggregator.assert_metric("nutanix.task.running", tags=series_tags(cluster, "EntitySnapshotRestore"), count=0)
    aggregator.assert_metric(
        "nutanix.task.running", value=2, tags=series_tags("datadog-nutanix-dev", "update_vm_intentful"), count=1
    )
