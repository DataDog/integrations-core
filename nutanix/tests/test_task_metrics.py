# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from datetime import datetime
from unittest import mock

import pytest
from requests.exceptions import HTTPError

from datadog_checks.nutanix import NutanixCheck
from datadog_checks.nutanix.task_metrics import TaskSeries, TaskSeriesStats, aggregate_active_tasks

from .conftest import load_fixture
from .constants import BASE_TAGS
from .metrics import TASK_METRICS

pytestmark = [pytest.mark.unit]

NOW = datetime.fromisoformat("2026-01-02T15:02:00.000000Z")

CLUSTER_A_ID = "00064715-c043-5d8f-ee4b-176ec875554d"
CLUSTER_B_ID = "aabbccdd-1111-2222-3333-444455556666"
CLUSTER_NAMES = {CLUSTER_A_ID: "datadog-nutanix-dev", CLUSTER_B_ID: "second-nutanix-cluster"}
UNKNOWN_CLUSTER_ID = "ffffffff-0000-0000-0000-000000000000"


def running_task(**overrides):
    return {
        "status": "RUNNING",
        "operation": "update_vm_intentful",
        "clusterExtIds": [CLUSTER_A_ID],
        "createdTime": "2026-01-02T15:00:00.000000Z",
        **overrides,
    }


@pytest.mark.parametrize(
    "overrides, expected_series",
    [
        pytest.param(
            {"clusterExtIds": []},
            TaskSeries("running", None, "update_vm_intentful"),
            id="no-cluster",
        ),
        pytest.param(
            {"clusterExtIds": [UNKNOWN_CLUSTER_ID]},
            TaskSeries("running", None, "update_vm_intentful"),
            id="only-unknown-cluster",
        ),
        pytest.param(
            {"clusterExtIds": [UNKNOWN_CLUSTER_ID, CLUSTER_A_ID]},
            TaskSeries("running", "datadog-nutanix-dev", "update_vm_intentful"),
            id="unknown-and-known-cluster",
        ),
        pytest.param(
            {"operation": ""},
            TaskSeries("running", "datadog-nutanix-dev", None),
            id="empty-operation",
        ),
    ],
)
def test_aggregate_counts_tasks_with_missing_dimensions(overrides, expected_series):
    """A task without a usable cluster or operation is still counted, just without that tag.

    Catches: such tasks being dropped (stuck tasks go unseen) or counted under a bogus extra series.
    """
    stats = aggregate_active_tasks([running_task(**overrides)], CLUSTER_NAMES, NOW)

    assert stats == {expected_series: TaskSeriesStats(count=1, max_age=120.0)}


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

    assert stats == {
        TaskSeries("running", "datadog-nutanix-dev", "update_vm_intentful"): TaskSeriesStats(
            count=1, max_age=expected_max_age
        )
    }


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


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_metrics_include_subtasks_when_enabled(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get
):
    """With `collect_subtasks: true`, subtasks count toward the task metrics, the same rule as task events.

    Catches: the subtask setting being ignored, so stuck subtasks never show up.
    """
    get_current_datetime.return_value = NOW

    dd_run_check(NutanixCheck('nutanix', {}, [{**mock_instance, "collect_subtasks": True}]))

    tags = series_tags("datadog-nutanix-dev", "update_vm_intentful")
    aggregator.assert_metric("nutanix.task.running", value=3, tags=tags, count=1)
    aggregator.assert_metric("nutanix.task.running.max_age", value=7200, tags=tags, count=1)


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_series_that_go_idle_get_a_single_zero(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get, mocker
):
    """When a state for a cluster and operation has no tasks left, it gets one 0, then nothing.

    Catches: gauges stuck at their last value after tasks finish (a stuck-task monitor never recovers),
    and zeros repeated forever. Run 2 keeps one running task, so the running series for that pair must
    keep its real value while the queued series for the same pair drops to 0.
    """
    get_current_datetime.return_value = NOW
    check = NutanixCheck('nutanix', {}, [mock_instance])
    dd_run_check(check)

    tasks = load_fixture("tasks_active.json")[0]["data"]
    still_running = [t for t in tasks if t["extId"].endswith("a1000000-0000-0000-0000-000000000001")]
    mocker.patch.object(check.activity_monitor, "_list_active_tasks", return_value=still_running)
    aggregator.reset()
    dd_run_check(check)

    dev, second = "datadog-nutanix-dev", "second-nutanix-cluster"
    went_idle = [
        ("queued", dev, "update_vm_intentful"),
        ("running", dev, "kVmClone"),
        ("running", dev, "EntitySnapshotRestore"),
        ("running", second, "EntitySnapshotRestore"),
    ]
    for state, cluster, operation in went_idle:
        tags = series_tags(cluster, operation)
        aggregator.assert_metric(f"nutanix.task.{state}", value=0, tags=tags, count=1)
        aggregator.assert_metric(f"nutanix.task.{state}.max_age", value=0, tags=tags, count=1)
    still_active_tags = series_tags(dev, "update_vm_intentful")
    aggregator.assert_metric("nutanix.task.running", value=1, tags=still_active_tags, count=1)
    aggregator.assert_metric("nutanix.task.running.max_age", value=3600, tags=still_active_tags, count=1)

    aggregator.reset()
    dd_run_check(check)

    assert [m.value for name in TASK_METRICS for m in aggregator.metrics(name)] == [1, 3600]


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_metric_query_failure_keeps_task_events(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get, mocker
):
    """If the active-tasks query fails, task events are unaffected.

    Catches: a failing active-tasks query taking task events down with it.
    """
    get_current_datetime.return_value = NOW
    mocker.patch(
        "datadog_checks.nutanix.activity_monitor.ActivityMonitor._list_active_tasks",
        side_effect=HTTPError(response=mock.Mock(status_code=500)),
    )

    dd_run_check(NutanixCheck('nutanix', {}, [mock_instance]))

    assert any("ntnx_type:task" in event["tags"] for event in aggregator.events)


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_series_idle_during_failure_get_zero_after_recovery(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get, mocker
):
    """A failed run submits nothing but keeps the memory of active series, so they get their 0 once the query recovers.

    Catches: false zeros during the failed run (a stuck-task monitor would recover mid-outage), and series that
    finish during an outage staying at their last value forever.
    """
    get_current_datetime.return_value = NOW
    check = NutanixCheck('nutanix', {}, [mock_instance])
    dd_run_check(check)

    mocker.patch.object(
        check.activity_monitor, "_list_active_tasks", side_effect=HTTPError(response=mock.Mock(status_code=500))
    )
    aggregator.reset()
    dd_run_check(check)
    for name in TASK_METRICS:
        aggregator.assert_metric(name, count=0)

    mocker.patch.object(check.activity_monitor, "_list_active_tasks", return_value=[])
    aggregator.reset()
    dd_run_check(check)

    assert [m.value for m in aggregator.metrics("nutanix.task.running")] == [0, 0, 0, 0]
