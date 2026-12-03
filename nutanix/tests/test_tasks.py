# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)


from datetime import datetime, timedelta
from unittest import mock

import pytest

from datadog_checks.nutanix import NutanixCheck

pytestmark = [pytest.mark.unit]


# Mock datetime to match tasks fixture creation times
MOCK_TASK_DATETIME = datetime.fromisoformat("2026-01-02T15:00:00.000000Z")


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_tasks_collection(get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get):
    """Test that tasks are collected and have proper structure."""

    instance = mock_instance.copy()
    instance["collect_tasks"] = True

    get_current_datetime.return_value = MOCK_TASK_DATETIME + timedelta(
        seconds=instance.get("min_collection_interval", 120)
    )

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    tasks = [t for t in aggregator.events if "ntnx_type:task" in t.get('tags', [])]

    assert len(tasks) > 0, "Expected tasks to be collected"
    # Verify task structure
    for task in tasks:
        assert task['event_type'] == 'nutanix'
        assert 'ntnx_type:task' in task['tags']


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_tasks_no_duplicates_on_subsequent_runs(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get, mocker
):
    """Test that no tasks are collected when there are no new tasks since last collection."""
    instance = mock_instance.copy()
    instance["collect_tasks"] = True

    get_current_datetime.return_value = MOCK_TASK_DATETIME + timedelta(
        seconds=instance.get("min_collection_interval", 120)
    )

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    tasks = [t for t in aggregator.events if "ntnx_type:task" in t.get('tags', [])]

    first_run_count = len(tasks)
    assert first_run_count > 0, "Expected tasks to be collected on first run"

    aggregator.reset()

    # second check run, no new tasks to be collected
    dd_run_check(check)

    tasks = [t for t in aggregator.events if "ntnx_type:task" in t.get('tags', [])]

    assert len(tasks) == 0, "Expected no tasks when there are no new tasks since last collection"


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_tasks_filtered_by_resource_filters_exclude_cluster(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get
):
    """Test that tasks for excluded clusters are not collected."""
    instance = mock_instance.copy()
    instance["collect_tasks"] = True
    instance["resource_filters"] = [
        {
            "resource": "cluster",
            "property": "extId",
            "type": "exclude",
            "patterns": ["^00064715-c043-5d8f-ee4b-176ec875554d$"],
        },
    ]

    get_current_datetime.return_value = MOCK_TASK_DATETIME + timedelta(
        seconds=instance.get("min_collection_interval", 120)
    )

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    tasks = [t for t in aggregator.events if "ntnx_type:task" in t.get('tags', [])]
    # Verify that no tasks from the excluded cluster are collected
    # Note: all() returns True for empty list, which is correct for exclude filters
    assert all("ntnx_cluster_name:datadog-nutanix-dev" not in t["tags"] for t in tasks)


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_tasks_filtered_by_resource_filters_include_cluster(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get
):
    """Test that only tasks for included clusters are collected."""
    instance = mock_instance.copy()
    instance["collect_tasks"] = True
    instance["resource_filters"] = [
        {"resource": "cluster", "property": "extId", "patterns": ["^00064715-c043-5d8f-ee4b-176ec875554d$"]},
    ]

    get_current_datetime.return_value = MOCK_TASK_DATETIME + timedelta(
        seconds=instance.get("min_collection_interval", 120)
    )

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    tasks = [t for t in aggregator.events if "ntnx_type:task" in t.get('tags', [])]
    assert len(tasks) > 0
    # Verify that all collected tasks are from the included cluster
    assert all(
        "ntnx_cluster_name:datadog-nutanix-dev" in t["tags"] for t in tasks if "ntnx_cluster_name" in t["tags"]
    ), f"All tasks should be from the included cluster 'datadog-nutanix-dev'. Tags found: {[t['tags'] for t in tasks]}"


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_tasks_filtered_by_activity_filter_status_exclude(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get
):
    """Test that tasks with excluded status are not collected."""
    instance = mock_instance.copy()
    instance["collect_tasks"] = True
    instance["resource_filters"] = [
        {"resource": "task", "property": "status", "type": "exclude", "patterns": ["^SUCCEEDED$"]},
    ]

    get_current_datetime.return_value = MOCK_TASK_DATETIME + timedelta(
        seconds=instance.get("min_collection_interval", 120)
    )

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    tasks = [t for t in aggregator.events if "ntnx_type:task" in t.get('tags', [])]
    # Verify that no tasks with excluded status are collected
    # Note: all() returns True for empty list, which is correct for exclude filters
    assert all("ntnx_task_status:SUCCEEDED" not in t["tags"] for t in tasks)


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_tasks_filtered_by_activity_filter_status_include(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get
):
    """Test that only tasks matching the status filter are collected."""
    instance = mock_instance.copy()
    instance["collect_tasks"] = True
    instance["resource_filters"] = [
        {"resource": "task", "property": "status", "patterns": ["^SUCCEEDED$"]},
    ]

    get_current_datetime.return_value = MOCK_TASK_DATETIME + timedelta(
        seconds=instance.get("min_collection_interval", 120)
    )

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    tasks = [t for t in aggregator.events if "ntnx_type:task" in t.get('tags', [])]
    assert len(tasks) > 0
    # Verify that all collected tasks have the included status
    assert all("ntnx_task_status:SUCCEEDED" in t["tags"] for t in tasks)


# Datetime covering both alert and task fixtures from March 2026
MOCK_RESOLVE_DATETIME = datetime.fromisoformat("2026-03-04T00:40:00.000000Z")


@mock.patch("datadog_checks.nutanix.activity_monitor.get_current_datetime")
def test_task_with_alert_entity_includes_alert_message(
    get_current_datetime, dd_run_check, aggregator, mock_instance, mock_http_get
):
    """Test that a task referencing an alert entity includes the alert rendered message."""
    instance = mock_instance.copy()
    instance["collect_tasks"] = True
    instance["collect_alerts"] = True

    get_current_datetime.return_value = MOCK_RESOLVE_DATETIME + timedelta(
        seconds=instance.get("min_collection_interval", 120)
    )

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    tasks = [t for t in aggregator.events if "ntnx_type:task" in t.get('tags', [])]
    resolve_tasks = [t for t in tasks if t["msg_title"].endswith("RESOLVE")]

    assert len(resolve_tasks) > 0, "Expected RESOLVE tasks to be collected"

    # Alert 6cf0be2b-a9ab-4eae-8d04-bdc9b1f29180 is referenced by RESOLVE tasks.
    # Its rendered title is the VM CPU Usage policy alert.
    task = next(t for t in resolve_tasks if "VM CPU Usage" in t["msg_text"])

    assert task["msg_title"] == "Task: RESOLVE"
    summary, details, alerts = task["msg_text"].split("\n\n")
    assert summary == "Resolve (Progress: 100%)"
    assert details.startswith("Task ID: ")
    assert alerts.startswith("Affected alerts:\n- ")
    assert (
        '- NTNX-10-0-0-165-PCVM-1767014640 - VM CPU Usage for "NTNX-10-0-0-165-PCVM-1767014640" (entity type: vm).'
        in alerts
    )


@pytest.mark.parametrize(
    "task, expected_msg_text",
    [
        pytest.param(
            {
                "extId": "ZXJnb24=:5770c7a6-4511-4fb3-ad76-b8a4f281664e",
                "operation": "update_vm_intentful",
                "operationDescription": "Update the VM",
                "status": "SUCCEEDED",
                "progressPercentage": 100,
                "createdTime": "2026-03-03T17:44:31.404551Z",
                "startedTime": "2026-03-03T17:44:31.586055Z",
                "completedTime": "2026-03-03T17:44:34.422521Z",
                "lastUpdatedTime": "2026-03-03T17:44:34.42252Z",
            },
            "Update the VM (Progress: 100%)\n\n"
            "Task ID: ZXJnb24=:5770c7a6-4511-4fb3-ad76-b8a4f281664e\n"
            "Created: 2026-03-03T17:44:31.404551Z\n"
            "Started: 2026-03-03T17:44:31.586055Z\n"
            "Completed: 2026-03-03T17:44:34.422521Z\n"
            "Last updated: 2026-03-03T17:44:34.42252Z",
            id="completed",
        ),
        pytest.param(
            {
                "extId": "ZXJnb24=:9c1d7e42-3b8a-4f6e-a2d5-6e0b8f1c4a37",
                "operation": "kVmMigrate",
                "operationDescription": "Migrate VM",
                "status": "QUEUED",
                "progressPercentage": 0,
                "createdTime": "2026-03-03T17:50:00.000000Z",
                "lastUpdatedTime": "2026-03-03T17:50:00.000000Z",
            },
            "Migrate VM (Progress: 0%)\n\n"
            "Task ID: ZXJnb24=:9c1d7e42-3b8a-4f6e-a2d5-6e0b8f1c4a37\n"
            "Created: 2026-03-03T17:50:00.000000Z\n"
            "Last updated: 2026-03-03T17:50:00.000000Z",
            id="queued",
        ),
    ],
)
def test_task_event_message_includes_id_progress_and_timing(
    dd_run_check, aggregator, mock_instance, mock_http_get, task, expected_msg_text
):
    """Task events carry the ID, progress, and timestamps Prism Central reports, leaving out unset ones."""
    check = NutanixCheck('nutanix', {}, [mock_instance])
    dd_run_check(check)
    aggregator.reset()

    check.activity_monitor._process_task(task)

    (event,) = aggregator.events
    assert event["msg_text"] == expected_msg_text
