# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from datetime import datetime, timedelta
from unittest import mock

import pytest

from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.nutanix import NutanixCheck
from datadog_checks.nutanix.infrastructure_monitor import InfrastructureMonitor

from .conftest import json_response

pytestmark = [pytest.mark.unit]

NOW = datetime.fromisoformat("2026-06-01T12:00:00.000000Z")
TASKS_ENDPOINT = "api/prism/v4.0/config/tasks"
STUCK_SINCE = "2026-06-01T10:00:00.000000Z"
CLUSTER_ID = "00064715-c043-5d8f-ee4b-176ec875554d"


def _task(ext_id, status, progress, created=STUCK_SINCE, last_updated=STUCK_SINCE, **extra):
    return {
        "extId": ext_id,
        "operation": "kVmMigrate",
        "operationDescription": "Migrate VM",
        "status": status,
        "progressPercentage": progress,
        "createdTime": created,
        "lastUpdatedTime": last_updated,
        **extra,
    }


@pytest.fixture
def instance(mock_instance):
    instance = mock_instance.copy()
    instance.update({"collect_tasks": True, "collect_events": False, "collect_audits": False, "collect_alerts": False})
    return instance


@pytest.fixture
def tasks_api(mock_http_get, mocker):
    """Serve `tasks_api.tasks` on the tasks endpoint; record each `$filter` sent there."""
    delegate = FakeHTTPClient.get

    class TasksApi:
        tasks: list[dict] = []
        filters: list[str] = []
        error_for = staticmethod(lambda flt: None)

    def get(client, url, **options):
        if TASKS_ENDPOINT not in url:
            return delegate(client, url, **options)
        params = options["params"]
        TasksApi.filters.append(params["$filter"])
        if status_code := TasksApi.error_for(params["$filter"]):
            return FakeHTTPResponse(status_code=status_code)
        page, limit = params["$page"], params["$limit"]
        data = TasksApi.tasks[page * limit : (page + 1) * limit]
        links = [{"rel": "next", "href": "next"}] if len(TasksApi.tasks) > (page + 1) * limit else []
        return json_response({"data": data, "metadata": {"links": links}})

    mocker.patch.object(FakeHTTPClient, "get", get)
    TasksApi.tasks = []
    TasksApi.filters = []
    return TasksApi


def _ages(aggregator, ext_id):
    return [m.value for m in aggregator.metrics("nutanix.task.age") if f"ntnx_task_id:{ext_id}" in m.tags]


def _task_events(aggregator):
    return [e for e in aggregator.events if "ntnx_type:task" in e.get("tags", [])]


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_on_first_run_does_not_leak_old_pending_tasks_into_events(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api
):
    """First run has no cursor: old pending tasks returned by the merged filter must feed task.age only."""
    get_current_datetime.return_value = NOW
    tasks_api.tasks = [
        _task("stuck", "RUNNING", 40),
        _task("new", "SUCCEEDED", 100, created="2026-06-01T11:59:30Z", last_updated="2026-06-01T11:59:40Z"),
    ]

    dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    assert "status eq Prism.Config.TaskStatus'RUNNING'" in tasks_api.filters[0]
    assert [e["msg_title"] for e in _task_events(aggregator)] == ["Task: kVmMigrate"]
    assert _ages(aggregator, "new") == []
    aggregator.assert_metric(
        "nutanix.task.age",
        value=7200,
        tags=["nutanix", "prism_central:10.0.0.197", "ntnx_task_id:stuck", "ntnx_task_operation:kVmMigrate"],
        count=1,
    )


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_pending_task_returned_on_every_run_produces_one_task_event(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api
):
    """The merged filter returns a pending task on every run, including while suspended; its event is sent once."""
    check = NutanixCheck("nutanix", {}, [instance])
    created = "2026-06-01T11:59:30Z"

    for minutes, status in [(0, "RUNNING"), (10, "SUSPENDED"), (20, "RUNNING")]:
        get_current_datetime.return_value = NOW + timedelta(minutes=minutes)
        tasks_api.tasks = [_task("t", status, 40, created=created, last_updated=created)]
        dd_run_check(check)

    assert [e["msg_title"] for e in _task_events(aggregator)] == ["Task: kVmMigrate"]


@pytest.mark.parametrize(
    "tasks_after",
    [
        pytest.param([], id="finished"),
        pytest.param([_task("t", "SUSPENDED", 41)], id="suspended"),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_tracks_observed_changes_and_closes_when_task_finishes(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, tasks_after
):
    """Age keeps growing while nothing changes, resets on progress even if lastUpdatedTime does not move,
    and drops to 0 once the task finishes or is suspended."""
    check = NutanixCheck("nutanix", {}, [instance])

    get_current_datetime.return_value = NOW
    tasks_api.tasks = [_task("t", "RUNNING", 40)]
    dd_run_check(check)
    assert _ages(aggregator, "t") == [7200]

    aggregator.reset()
    get_current_datetime.return_value = NOW + timedelta(minutes=10)
    dd_run_check(check)
    assert _ages(aggregator, "t") == [7800]

    aggregator.reset()
    get_current_datetime.return_value = NOW + timedelta(minutes=20)
    tasks_api.tasks = [_task("t", "RUNNING", 41)]
    dd_run_check(check)
    assert _ages(aggregator, "t") == [0]

    aggregator.reset()
    get_current_datetime.return_value = NOW + timedelta(minutes=30)
    tasks_api.tasks = tasks_after
    dd_run_check(check)
    assert _ages(aggregator, "t") == [0]

    aggregator.reset()
    dd_run_check(check)
    assert _ages(aggregator, "t") == []


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_series_survives_status_changes_and_closes_on_the_same_series(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api
):
    """A status tag would split the series on each status change and leave the closing 0 tagged with a
    status the task no longer has."""
    check = NutanixCheck("nutanix", {}, [instance])
    get_current_datetime.return_value = NOW
    tasks_api.tasks = [_task("t", "QUEUED", 0)]
    dd_run_check(check)
    tasks_api.tasks = [_task("t", "RUNNING", 0)]
    dd_run_check(check)
    tasks_api.tasks = []
    dd_run_check(check)

    assert [m.value for m in aggregator.metrics("nutanix.task.age")] == [7200, 0, 0]
    assert {tuple(m.tags) for m in aggregator.metrics("nutanix.task.age")} == {
        ("nutanix", "prism_central:10.0.0.197", "ntnx_task_id:t", "ntnx_task_operation:kVmMigrate")
    }


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_state_survives_check_restart(get_current_datetime, dd_run_check, aggregator, instance, tasks_api):
    """A restarted check must not fall back to the stale lastUpdatedTime for a task it saw progress."""
    tasks_api.tasks = [_task("t", "RUNNING", 40)]
    get_current_datetime.return_value = NOW
    first = NutanixCheck("nutanix", {}, [instance])
    dd_run_check(first)
    tasks_api.tasks = [_task("t", "RUNNING", 41)]
    get_current_datetime.return_value = NOW + timedelta(minutes=10)
    dd_run_check(first)

    aggregator.reset()
    get_current_datetime.return_value = NOW + timedelta(minutes=15)
    restarted = NutanixCheck("nutanix", {}, [instance])
    dd_run_check(restarted)

    assert _ages(aggregator, "t") == [300]


@pytest.mark.parametrize("touched", ["parent", "child"])
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_last_updated_time_bump_alone_does_not_reset_task_age(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, touched
):
    """Prism Central can re-touch lastUpdatedTime without progress (as it does on open alerts);
    a stuck task would then never reach the monitor threshold."""
    check = NutanixCheck("nutanix", {}, [instance])

    def tasks(last_updated):
        return [
            _task("parent", "RUNNING", 0, last_updated=last_updated if touched == "parent" else STUCK_SINCE),
            _task(
                "child",
                "RUNNING",
                10,
                last_updated=last_updated if touched == "child" else STUCK_SINCE,
                parentTask={"extId": "parent"},
            ),
        ]

    get_current_datetime.return_value = NOW
    tasks_api.tasks = tasks(STUCK_SINCE)
    dd_run_check(check)
    assert _ages(aggregator, "parent") == [7200]

    aggregator.reset()
    get_current_datetime.return_value = NOW + timedelta(minutes=10)
    tasks_api.tasks = tasks((NOW + timedelta(minutes=5)).isoformat())
    dd_run_check(check)
    assert _ages(aggregator, "parent") == [7800]


@pytest.mark.parametrize(
    "history",
    [
        pytest.param(["RUNNING", "SUSPENDED", "SUSPENDED"], id="suspended-while-tracked"),
        pytest.param(["RUNNING", "SUSPENDED", "restart", "SUSPENDED"], id="restart-while-suspended"),
        pytest.param(["SUSPENDED", "SUSPENDED"], id="first-seen-suspended"),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_resumed_task_age_starts_at_resume(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, history
):
    """A resumed task must not count its suspension as stuck time when Prism Central leaves
    lastUpdatedTime untouched on resume."""
    check = NutanixCheck("nutanix", {}, [instance])
    elapsed = timedelta()
    for step in history:
        if step == "restart":
            check = NutanixCheck("nutanix", {}, [instance])
            continue
        get_current_datetime.return_value = NOW + elapsed
        tasks_api.tasks = [_task("t", step, 40)]
        dd_run_check(check)
        elapsed += timedelta(minutes=10)

    aggregator.reset()
    get_current_datetime.return_value = NOW + elapsed
    tasks_api.tasks = [_task("t", "RUNNING", 40)]
    dd_run_check(check)
    assert _ages(aggregator, "t") == [0]

    aggregator.reset()
    get_current_datetime.return_value = NOW + elapsed + timedelta(minutes=10)
    dd_run_check(check)
    assert _ages(aggregator, "t") == [600]
    # Suspended tasks must be listed, or a resume looks like a brand-new task with an old lastUpdatedTime.
    assert "status eq Prism.Config.TaskStatus'SUSPENDED'" in tasks_api.filters[-1]


@pytest.mark.parametrize("collect_subtasks", [False, True])
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_subtask_progress_rolls_up_into_parent_age(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, collect_subtasks
):
    """Prism Central can leave a parent at 0% while its subtasks progress; the parent must not look stuck."""
    instance["collect_subtasks"] = collect_subtasks
    check = NutanixCheck("nutanix", {}, [instance])
    child_updated = "2026-06-01T11:55:00.000000Z"

    get_current_datetime.return_value = NOW
    tasks_api.tasks = [
        _task("parent", "RUNNING", 0),
        _task("child", "RUNNING", 10, last_updated=child_updated, parentTask={"extId": "parent"}),
        _task("grandchild", "RUNNING", 10, last_updated=child_updated, parentTask={"extId": "child"}),
    ]
    dd_run_check(check)
    # First sight: the newest update across the task and its unfinished subtasks.
    assert _ages(aggregator, "parent") == [300]

    aggregator.reset()
    get_current_datetime.return_value = NOW + timedelta(minutes=10)
    tasks_api.tasks[2] = _task("grandchild", "RUNNING", 50, last_updated=child_updated, parentTask={"extId": "child"})
    dd_run_check(check)
    assert _ages(aggregator, "parent") == [0]
    assert _ages(aggregator, "child") == ([0] if collect_subtasks else [])


@pytest.mark.parametrize(
    "tasks, expected_ages",
    [
        pytest.param([_task("t", "SUSPENDED", 40)], {"t": []}, id="task"),
        pytest.param(
            [
                _task("parent", "RUNNING", 0),
                # A newer update than the parent's: it would lower the parent's age if it counted.
                _task("child", "SUSPENDED", 10, last_updated="2026-06-01T11:55:00Z", parentTask={"extId": "parent"}),
            ],
            {"parent": [7200], "child": []},
            id="subtask-under-running-parent",
        ),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_suspended_tasks_are_ignored_by_task_age(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, tasks, expected_ages
):
    """Suspended tasks carry no status tag a monitor could exclude, so they must not page as stuck."""
    instance["collect_subtasks"] = True
    get_current_datetime.return_value = NOW
    tasks_api.tasks = tasks

    dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    assert {ext_id: _ages(aggregator, ext_id) for ext_id in expected_ages} == expected_ages


@pytest.mark.parametrize(
    "resource_filter, reported",
    [
        pytest.param({"resource": "cluster", "property": "extId", "patterns": [CLUSTER_ID]}, True, id="cluster-in"),
        pytest.param(
            {"resource": "cluster", "property": "extId", "patterns": [CLUSTER_ID], "type": "exclude"},
            False,
            id="cluster-out",
        ),
        pytest.param(
            {"resource": "vm", "property": "name", "patterns": ["^excluded-vm$"], "type": "exclude"},
            False,
            id="vm-out",
        ),
        # Task-property filters scope task events only: a stuck-task monitor must still see the task.
        pytest.param({"resource": "task", "property": "status", "patterns": ["^FAILED$"]}, True, id="task-status"),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_follows_cluster_host_and_vm_resource_filters(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, resource_filter, reported
):
    get_current_datetime.return_value = NOW
    instance["resource_filters"] = [resource_filter]
    tasks_api.tasks = [
        _task(
            "t",
            "RUNNING",
            40,
            clusterExtIds=[CLUSTER_ID],
            entitiesAffected=[{"rel": "vmm:ahv:config:vm", "extId": "vm-1", "name": "excluded-vm"}],
        )
    ]

    dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    assert _ages(aggregator, "t") == ([7200] if reported else [])


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_min_task_age_reports_only_tasks_past_the_cutoff(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api
):
    """Tasks below the cutoff get no series; a reported task that progresses closes its series with one 0."""
    instance["min_task_age_seconds"] = 3600
    check = NutanixCheck("nutanix", {}, [instance])
    get_current_datetime.return_value = NOW
    recent = "2026-06-01T11:50:00.000000Z"
    tasks_api.tasks = [_task("old", "RUNNING", 40), _task("recent", "RUNNING", 40, recent, recent)]
    dd_run_check(check)
    assert (_ages(aggregator, "old"), _ages(aggregator, "recent")) == ([7200], [])

    aggregator.reset()
    tasks_api.tasks = [_task("old", "RUNNING", 41)]
    dd_run_check(check)
    assert (_ages(aggregator, "old"), _ages(aggregator, "recent")) == ([0], [])

    aggregator.reset()
    dd_run_check(check)
    assert _ages(aggregator, "old") == []


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_rejected_merged_filter_falls_back_to_task_events_without_retrying(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api
):
    """If Prism Central rejects the merged filter, task events keep working and later runs send one request."""
    get_current_datetime.return_value = NOW
    tasks_api.error_for = staticmethod(lambda flt: 400 if " or " in flt else None)
    tasks_api.tasks = [_task("new", "SUCCEEDED", 100, created="2026-06-01T11:59:30Z")]
    check = NutanixCheck("nutanix", {}, [instance])

    dd_run_check(check)
    assert len(_task_events(aggregator)) == 1
    assert aggregator.metrics("nutanix.task.age") == []

    tasks_api.filters.clear()
    dd_run_check(check)
    assert len(tasks_api.filters) == 1
    assert " or " not in tasks_api.filters[0]


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_reemitted_when_task_request_fails(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api
):
    check = NutanixCheck("nutanix", {}, [instance])
    get_current_datetime.return_value = NOW
    tasks_api.tasks = [_task("t", "RUNNING", 40)]
    dd_run_check(check)

    aggregator.reset()
    get_current_datetime.return_value = NOW + timedelta(minutes=10)
    tasks_api.error_for = staticmethod(lambda flt: 503)
    dd_run_check(check)

    assert _ages(aggregator, "t") == [7800]


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_not_collected_when_tasks_disabled(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api
):
    get_current_datetime.return_value = NOW
    instance["collect_tasks"] = False
    tasks_api.tasks = [_task("t", "RUNNING", 40)]

    dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    assert tasks_api.filters == []
    assert aggregator.metrics("nutanix.task.age") == []


def test_task_age_clamped_when_agent_clock_is_behind(dd_run_check, aggregator, instance, tasks_api):
    future = (NOW + timedelta(seconds=60)).isoformat()
    tasks_api.tasks = [_task("t", "RUNNING", 40, created=future, last_updated=future)]
    with mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime", return_value=NOW):
        dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    assert _ages(aggregator, "t") == [0]


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_unreadable_task_age_cache_does_not_fail_the_check(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, mocker
):
    """Regression: a cache directory owned by another user made the Agent raise on read and crashed the check."""

    def fail_on_task_age_key(key, *args):
        if key == "pending_task_ages":
            raise RuntimeError("failed to read data")
        return ""

    mocker.patch.object(NutanixCheck, "read_persistent_cache", side_effect=fail_on_task_age_key)
    mocker.patch.object(NutanixCheck, "write_persistent_cache", side_effect=RuntimeError("failed to write data"))
    get_current_datetime.return_value = NOW
    tasks_api.tasks = [_task("t", "RUNNING", 40)]

    dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    assert _ages(aggregator, "t") == [7200]


SECOND_CLUSTER_ID = "aabbccdd-1111-2222-3333-444455556666"


@pytest.mark.parametrize(
    "task_fields, expected_cluster_tags",
    [
        pytest.param(
            {"entitiesAffected": [{"rel": "vmm:ahv:config:vm", "extId": "aaaa1111-bbbb-cccc-dddd-eeee11112222"}]},
            ["ntnx_cluster_name:second-nutanix-cluster"],
            id="vm-on-host",
        ),
        pytest.param(
            {"entitiesAffected": [{"rel": "vmm:ahv:config:vm", "extId": "aaaa2222-bbbb-cccc-dddd-eeee33334444"}]},
            ["ntnx_cluster_name:second-nutanix-cluster"],
            id="hostless-vm",
        ),
        pytest.param(
            {"entitiesAffected": [{"rel": "vmm:ahv:config:vm", "extId": "unknown-vm"}]},
            [],
            id="unknown-vm",
        ),
        pytest.param(
            {"entitiesAffected": [{"rel": "vmm:content:image", "extId": "aaaa1111-bbbb-cccc-dddd-eeee11112222"}]},
            [],
            id="not-a-vm",
        ),
        pytest.param(
            {
                "clusterExtIds": [CLUSTER_ID],
                "entitiesAffected": [{"rel": "vmm:ahv:config:vm", "extId": "aaaa1111-bbbb-cccc-dddd-eeee11112222"}],
            },
            ["ntnx_cluster_name:datadog-nutanix-dev"],
            id="cluster-ext-ids-win",
        ),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_cluster_tag_falls_back_to_affected_vm_cluster(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, task_fields, expected_cluster_tags
):
    """Prism Central can leave clusterExtIds empty on a running task; the affected VM's cluster tags it instead."""
    get_current_datetime.return_value = NOW
    tasks_api.tasks = [_task("t", "RUNNING", 40, **task_fields)]

    dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    [series] = [m for m in aggregator.metrics("nutanix.task.age") if "ntnx_task_id:t" in m.tags]
    assert [t for t in series.tags if t.startswith("ntnx_cluster_name:")] == expected_cluster_tags


@pytest.mark.parametrize(
    "resource_filter, reported",
    [
        pytest.param(
            {"resource": "cluster", "property": "extId", "patterns": [SECOND_CLUSTER_ID], "type": "exclude"},
            False,
            id="vm-cluster-out",
        ),
        pytest.param(
            {"resource": "cluster", "property": "extId", "patterns": [CLUSTER_ID], "type": "exclude"},
            True,
            id="other-cluster-out",
        ),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_cluster_filters_apply_to_affected_vm_cluster(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, resource_filter, reported
):
    get_current_datetime.return_value = NOW
    instance["resource_filters"] = [resource_filter]
    tasks_api.tasks = [
        _task(
            "t",
            "RUNNING",
            40,
            entitiesAffected=[{"rel": "vmm:ahv:config:vm", "extId": "aaaa1111-bbbb-cccc-dddd-eeee11112222"}],
        )
    ]

    dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    assert _ages(aggregator, "t") == ([7200] if reported else [])


@pytest.mark.parametrize(
    "tasks_after_restart",
    [
        pytest.param([], id="no-longer-returned"),
        pytest.param([_task("t", "SUCCEEDED", 100, clusterExtIds=[CLUSTER_ID])], id="returned-terminal"),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_finished_while_agent_down_closes_its_series_once_after_restart(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, tasks_after_restart
):
    """Without the persisted tags, a task that ended during a restart would leave its series stuck at the last age."""
    get_current_datetime.return_value = NOW
    tasks_api.tasks = [_task("t", "RUNNING", 40, clusterExtIds=[CLUSTER_ID])]
    dd_run_check(NutanixCheck("nutanix", {}, [instance]))
    [running] = aggregator.metrics("nutanix.task.age")

    aggregator.reset()
    get_current_datetime.return_value = NOW + timedelta(minutes=30)
    tasks_api.tasks = tasks_after_restart
    restarted = NutanixCheck("nutanix", {}, [instance])
    dd_run_check(restarted)
    assert [(m.value, m.tags) for m in aggregator.metrics("nutanix.task.age")] == [(0, running.tags)]

    aggregator.reset()
    dd_run_check(restarted)
    assert aggregator.metrics("nutanix.task.age") == []


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_runs_canceling_until_canceled(get_current_datetime, dd_run_check, aggregator, instance, tasks_api):
    """A cancel that hangs in CANCELING must page like any stuck task; the move to CANCELING counts as a change."""
    check = NutanixCheck("nutanix", {}, [instance])
    expected = []
    for minutes, status, age in [
        (0, "RUNNING", 7200),
        (10, "CANCELING", 0),
        (20, "CANCELING", 600),
        (30, "CANCELED", 0),
    ]:
        get_current_datetime.return_value = NOW + timedelta(minutes=minutes)
        tasks_api.tasks = [_task("t", status, 40)]
        dd_run_check(check)
        expected.append(age)

    dd_run_check(check)
    assert _ages(aggregator, "t") == expected
    assert "status eq Prism.Config.TaskStatus'CANCELING'" in tasks_api.filters[0]


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_tracks_pending_tasks_on_every_page(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api
):
    """A busy Prism Central returns more tasks than one page; a stuck task on a later page must still be reported."""
    get_current_datetime.return_value = NOW
    recent = "2026-06-01T11:59:30Z"
    tasks_api.tasks = [
        _task("done", "SUCCEEDED", 100, created=recent, last_updated=recent),
        _task("first-page", "RUNNING", 40),
        _task("second-page", "QUEUED", 0),
    ]

    dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    assert {ext_id: _ages(aggregator, ext_id) for ext_id in ("first-page", "second-page")} == {
        "first-page": [7200],
        "second-page": [7200],
    }
    assert len(tasks_api.filters) == 2
    assert len(set(tasks_api.filters)) == 1


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_min_task_age_reports_young_task_once_it_crosses_the_cutoff(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api
):
    """A task stuck since just below the cutoff must start reporting once past it; a task that finishes
    before reaching the cutoff never had a series, so it gets no closing 0."""
    instance["min_task_age_seconds"] = 3600
    check = NutanixCheck("nutanix", {}, [instance])
    since = "2026-06-01T11:10:00.000000Z"

    get_current_datetime.return_value = NOW
    tasks_api.tasks = [_task("stuck", "RUNNING", 40, since, since), _task("brief", "RUNNING", 40, since, since)]
    dd_run_check(check)
    assert (_ages(aggregator, "stuck"), _ages(aggregator, "brief")) == ([], [])

    aggregator.reset()
    get_current_datetime.return_value = NOW + timedelta(minutes=15)
    tasks_api.tasks = [_task("stuck", "RUNNING", 40, since, since)]
    dd_run_check(check)
    assert (_ages(aggregator, "stuck"), _ages(aggregator, "brief")) == ([3900], [])


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_merged_filter_rejected_after_reporting_closes_reported_series(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api
):
    """If Prism Central starts rejecting the merged filter, task age stops; its series must end with 0
    rather than freeze at the last age and keep stuck-task monitors alerting."""
    check = NutanixCheck("nutanix", {}, [instance])
    get_current_datetime.return_value = NOW
    tasks_api.tasks = [_task("t", "RUNNING", 40)]
    dd_run_check(check)

    aggregator.reset()
    get_current_datetime.return_value = NOW + timedelta(minutes=10)
    tasks_api.error_for = staticmethod(lambda flt: 400 if " or " in flt else None)
    dd_run_check(check)
    assert _ages(aggregator, "t") == [0]

    aggregator.reset()
    dd_run_check(check)
    assert _ages(aggregator, "t") == []


@pytest.mark.parametrize(
    "timestamp",
    [pytest.param(None, id="missing"), pytest.param("not-a-timestamp", id="malformed")],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_without_usable_timestamps_starts_at_first_sight(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, timestamp
):
    """A pending task without a parseable createdTime or lastUpdatedTime must still be tracked, from first sight."""
    check = NutanixCheck("nutanix", {}, [instance])
    tasks_api.tasks = [_task("t", "RUNNING", 40, created=timestamp, last_updated=timestamp)]
    for minutes in (0, 10):
        get_current_datetime.return_value = NOW + timedelta(minutes=minutes)
        dd_run_check(check)

    assert _ages(aggregator, "t") == [0, 600]


@pytest.mark.parametrize("collect_subtasks, expected_events", [(False, 1), (True, 2)])
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_pending_subtask_events_follow_collect_subtasks(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, collect_subtasks, expected_events
):
    """The merged filter returns running subtasks on every run; they must produce events only when
    `collect_subtasks` is on, and only once."""
    instance["collect_subtasks"] = collect_subtasks
    check = NutanixCheck("nutanix", {}, [instance])
    created = "2026-06-01T11:59:30Z"
    tasks_api.tasks = [
        _task("parent", "RUNNING", 0, created=created, last_updated=created),
        _task("child", "RUNNING", 10, created=created, last_updated=created, parentTask={"extId": "parent"}),
    ]
    for minutes in (0, 10):
        get_current_datetime.return_value = NOW + timedelta(minutes=minutes)
        dd_run_check(check)

    assert len(_task_events(aggregator)) == expected_events


@pytest.mark.parametrize(
    "resource_filters",
    [
        pytest.param([], id="no-filter"),
        pytest.param(
            [{"resource": "cluster", "property": "name", "patterns": ["^datadog-nutanix-dev$"]}],
            id="cluster-name-filter",
        ),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_series_survives_a_failed_cluster_discovery(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, mocker, resource_filters
):
    """A transient cluster listing failure must not close a stuck task's series and restart it untagged,
    which would resolve and re-alert cluster-grouped monitors. A task first seen during the outage has
    no cluster name to tag with yet, so it starts untagged."""
    instance["resource_filters"] = resource_filters
    check = NutanixCheck("nutanix", {}, [instance])
    list_clusters = mocker.spy(InfrastructureMonitor, "_list_clusters")
    tasks_api.tasks = [_task("stuck", "RUNNING", 40, clusterExtIds=[CLUSTER_ID])]
    get_current_datetime.return_value = NOW
    dd_run_check(check)
    [first] = aggregator.metrics("nutanix.task.age")

    aggregator.reset()
    list_clusters.side_effect = RuntimeError("cluster listing failed")
    tasks_api.tasks.append(_task("new", "RUNNING", 40, clusterExtIds=[CLUSTER_ID]))
    get_current_datetime.return_value = NOW + timedelta(minutes=10)
    dd_run_check(check)
    assert [(m.value, m.tags) for m in aggregator.metrics("nutanix.task.age") if "ntnx_task_id:stuck" in m.tags] == [
        (7800, first.tags)
    ]
    if not resource_filters:
        [new] = [m for m in aggregator.metrics("nutanix.task.age") if "ntnx_task_id:new" in m.tags]
        assert not any(t.startswith("ntnx_cluster_name:") for t in new.tags)

    aggregator.reset()
    mocker.stop(list_clusters)
    get_current_datetime.return_value = NOW + timedelta(minutes=20)
    dd_run_check(check)
    assert [(m.value, m.tags) for m in aggregator.metrics("nutanix.task.age") if "ntnx_task_id:stuck" in m.tags] == [
        (8400, first.tags)
    ]


VM_BY_ID_PREFIX = "api/vmm/v4.0/ahv/config/vms/"
UNLISTED_VM_ID = "bbbb0000-1111-2222-3333-444455556666"
LISTED_VM_ID = "aaaa1111-bbbb-cccc-dddd-eeee11112222"


@pytest.fixture
def vm_by_id(tasks_api, mocker):
    """Serve `vm_by_id.response` on GET-by-ID VM requests and record the requested VM IDs."""
    delegate = FakeHTTPClient.get

    class VmById:
        response = FakeHTTPResponse(status_code=404)
        requested: list[str] = []

    def get(client, url, **options):
        _, _, vm_id = url.partition(VM_BY_ID_PREFIX)
        if not vm_id:
            return delegate(client, url, **options)
        VmById.requested.append(vm_id)
        return VmById.response

    mocker.patch.object(FakeHTTPClient, "get", get)
    VmById.requested = []
    return VmById


def _vm_task(ext_id, vm_id, **extra):
    return _task(ext_id, "RUNNING", 40, entitiesAffected=[{"rel": "vmm:ahv:config:vm", "extId": vm_id}], **extra)


@pytest.mark.parametrize(
    "enabled, vm_id, response, expected_requests, expected_cluster_tags",
    [
        pytest.param(False, UNLISTED_VM_ID, None, [], [], id="off"),
        pytest.param(
            True,
            UNLISTED_VM_ID,
            json_response({"data": {"extId": UNLISTED_VM_ID, "cluster": {"extId": CLUSTER_ID}}}),
            [UNLISTED_VM_ID],
            ["ntnx_cluster_name:datadog-nutanix-dev"],
            id="on-resolved",
        ),
        pytest.param(True, UNLISTED_VM_ID, FakeHTTPResponse(status_code=500), [UNLISTED_VM_ID], [], id="on-error"),
        pytest.param(True, UNLISTED_VM_ID, json_response({"data": {}}), [UNLISTED_VM_ID], [], id="on-empty"),
        pytest.param(True, LISTED_VM_ID, None, [], ["ntnx_cluster_name:second-nutanix-cluster"], id="on-listed"),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_unlisted_vm_cluster_lookup(
    get_current_datetime,
    dd_run_check,
    aggregator,
    instance,
    tasks_api,
    vm_by_id,
    enabled,
    vm_id,
    response,
    expected_requests,
    expected_cluster_tags,
):
    """A VM missing from this run's VM listing leaves its running task without a cluster; the opt-in lookup
    fetches it once per run, and a failed lookup must not affect other tasks."""
    instance["resolve_unknown_vm_clusters"] = enabled
    if response is not None:
        vm_by_id.response = response
    get_current_datetime.return_value = NOW
    tasks_api.tasks = [
        _vm_task("a", vm_id),
        _vm_task("b", vm_id),
        _task("other", "RUNNING", 40, clusterExtIds=[CLUSTER_ID]),
    ]

    dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    assert vm_by_id.requested == expected_requests
    for ext_id in ("a", "b"):
        [series] = [m for m in aggregator.metrics("nutanix.task.age") if f"ntnx_task_id:{ext_id}" in m.tags]
        assert [t for t in series.tags if t.startswith("ntnx_cluster_name:")] == expected_cluster_tags
    assert _ages(aggregator, "other") == [7200]


@pytest.mark.parametrize(
    "filter_type, cluster_id, reported",
    [
        pytest.param("include", SECOND_CLUSTER_ID, True, id="include-vm-cluster"),
        pytest.param("include", CLUSTER_ID, False, id="include-other-cluster"),
        pytest.param("exclude", SECOND_CLUSTER_ID, False, id="exclude-vm-cluster"),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_unlisted_vm_cluster_lookup_honors_cluster_filters(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, vm_by_id, filter_type, cluster_id, reported
):
    """Without the lookup, a task on an unlisted VM passes every cluster filter because its cluster is unknown."""
    instance["resolve_unknown_vm_clusters"] = True
    instance["resource_filters"] = [
        {"resource": "cluster", "property": "extId", "patterns": [cluster_id], "type": filter_type}
    ]
    vm_by_id.response = json_response({"data": {"extId": UNLISTED_VM_ID, "cluster": {"extId": SECOND_CLUSTER_ID}}})
    get_current_datetime.return_value = NOW
    tasks_api.tasks = [_vm_task("t", UNLISTED_VM_ID)]

    dd_run_check(NutanixCheck("nutanix", {}, [instance]))

    assert _ages(aggregator, "t") == ([7200] if reported else [])


@pytest.mark.parametrize("failure", ["vm-lookup-error", "partial-vm-lookup-error", "vm-listing-empty"])
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_age_keeps_vm_derived_cluster_tag_when_vm_resolution_fails(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, vm_by_id, mocker, failure
):
    """A task's cluster does not change while it runs: a transient VM lookup or VM listing failure must not
    close its cluster-tagged series and restart it untagged, which would resolve and re-alert monitors."""
    # The empty-listing case runs without the lookup, which would otherwise resolve the VM by ID.
    lookup = failure != "vm-listing-empty"
    instance["resolve_unknown_vm_clusters"] = lookup
    check = NutanixCheck("nutanix", {}, [instance])
    resolved = json_response({"data": {"extId": UNLISTED_VM_ID, "cluster": {"extId": CLUSTER_ID}}})
    vm_by_id.response = resolved
    vm_ids = {
        "vm-lookup-error": [UNLISTED_VM_ID],
        # One VM resolves from the listing, the other only by lookup: losing one of two cluster tags also splits.
        "partial-vm-lookup-error": [LISTED_VM_ID, UNLISTED_VM_ID],
        "vm-listing-empty": [LISTED_VM_ID],
    }[failure]
    tasks_api.tasks = [
        _task("t", "RUNNING", 40, entitiesAffected=[{"rel": "vmm:ahv:config:vm", "extId": v} for v in vm_ids])
    ]
    get_current_datetime.return_value = NOW
    dd_run_check(check)
    [first] = aggregator.metrics("nutanix.task.age")
    assert any(t.startswith("ntnx_cluster_name:") for t in first.tags)

    aggregator.reset()
    if lookup:
        vm_by_id.response = FakeHTTPResponse(status_code=500)
    else:
        # Clusters still list fine; only the VM listing comes back empty.
        list_vms = mocker.patch.object(InfrastructureMonitor, "_list_vms", return_value=[])
    get_current_datetime.return_value = NOW + timedelta(minutes=10)
    dd_run_check(check)
    assert [(m.value, m.tags) for m in aggregator.metrics("nutanix.task.age")] == [(7800, first.tags)]

    aggregator.reset()
    if lookup:
        vm_by_id.response = resolved
    else:
        mocker.stop(list_vms)
    get_current_datetime.return_value = NOW + timedelta(minutes=20)
    dd_run_check(check)
    assert [(m.value, m.tags) for m in aggregator.metrics("nutanix.task.age")] == [(8400, first.tags)]


@pytest.mark.parametrize(
    "resource_filter, vm_ids",
    [
        pytest.param(
            {"resource": "cluster", "property": "extId", "patterns": [CLUSTER_ID], "type": "exclude"},
            [UNLISTED_VM_ID],
            id="exclude-looked-up-cluster",
        ),
        pytest.param(
            {"resource": "cluster", "property": "extId", "patterns": [SECOND_CLUSTER_ID]},
            [LISTED_VM_ID, UNLISTED_VM_ID],
            id="include-listed-cluster-only",
        ),
    ],
)
@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_filtered_out_task_stays_out_when_vm_lookup_fails(
    get_current_datetime, dd_run_check, aggregator, instance, tasks_api, vm_by_id, resource_filter, vm_ids
):
    """A transient VM lookup failure hides a cluster the task was filtered out by; the task must not then
    start reporting as if it were in scope."""
    instance["resolve_unknown_vm_clusters"] = True
    instance["resource_filters"] = [resource_filter]
    check = NutanixCheck("nutanix", {}, [instance])
    resolved = json_response({"data": {"extId": UNLISTED_VM_ID, "cluster": {"extId": CLUSTER_ID}}})
    tasks_api.tasks = [
        _task("t", "RUNNING", 40, entitiesAffected=[{"rel": "vmm:ahv:config:vm", "extId": v} for v in vm_ids])
    ]
    for minutes, response in [(0, resolved), (10, FakeHTTPResponse(status_code=500)), (20, resolved)]:
        vm_by_id.response = response
        get_current_datetime.return_value = NOW + timedelta(minutes=minutes)
        dd_run_check(check)

    assert _ages(aggregator, "t") == []
