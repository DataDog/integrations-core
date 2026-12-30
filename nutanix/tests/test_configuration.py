# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import logging

import pytest

from datadog_checks.nutanix import NutanixCheck
from datadog_checks.nutanix.infrastructure_monitor import InfrastructureMonitor
from tests.constants import HOST_NAME, HOST_TAGS, UBUNTU_VM_NAME, UBUNTU_VM_TAGS, VM_HOST_NAME_TAG

pytestmark = [pytest.mark.unit]


def test_conflicting_port_configuration_raises_error(dd_run_check, mock_instance):
    instance = mock_instance.copy()
    instance['pc_ip'] = '10.0.0.197:9441'
    instance['pc_port'] = 9440

    with pytest.raises(Exception, match="Conflicting port configuration"):
        check = NutanixCheck('nutanix', {}, [instance])
        dd_run_check(check)


def test_events_disabled_no_events_collected(dd_run_check, aggregator, mock_instance, mock_http_get):
    instance = mock_instance.copy()
    instance['collect_events'] = False

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    for event in aggregator.events:
        tags = event.get('tags', [])
        event_type_tags = [tag for tag in tags if tag.startswith('ntnx_type:event')]
        assert not event_type_tags, f"Should not have event type, found: {event_type_tags}"


def test_tasks_disabled_no_task_events_collected(dd_run_check, aggregator, mock_instance, mock_http_get):
    instance = mock_instance.copy()
    instance['collect_tasks'] = False

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    for event in aggregator.events:
        tags = event.get('tags', [])
        task_type_tags = [tag for tag in tags if tag.startswith('ntnx_type:task')]
        assert not task_type_tags, f"Should not have task type, found: {task_type_tags}"


def test_audits_disabled_no_audit_events_collected(dd_run_check, aggregator, mock_instance, mock_http_get):
    instance = mock_instance.copy()
    instance['collect_audits'] = False

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    for event in aggregator.events:
        tags = event.get('tags', [])
        audit_type_tags = [tag for tag in tags if tag.startswith('ntnx_type:audit')]
        assert not audit_type_tags, f"Should not have audit type, found: {audit_type_tags}"


def test_alerts_disabled_no_alert_events_collected(dd_run_check, aggregator, mock_instance, mock_http_get):
    instance = mock_instance.copy()
    instance['collect_alerts'] = False

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    for event in aggregator.events:
        tags = event.get('tags', [])
        alert_type_tags = [tag for tag in tags if tag.startswith('ntnx_type:alert')]
        assert not alert_type_tags, f"Should not have alert type, found: {alert_type_tags}"


def test_category_tags_without_prefix_for_system_and_user_types(dd_run_check, aggregator, mock_instance, mock_http_get):
    instance = mock_instance.copy()
    instance['prefix_category_tags'] = False
    # Include both SYSTEM and USER types to test prefix behavior
    instance['resource_filters'] = [
        {"resource": "category", "property": "type", "patterns": ["^(SYSTEM|USER)$"]},
    ]

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric_has_tag("nutanix.vm.count", "Environment:Testing")
    aggregator.assert_metric_has_tag("nutanix.vm.count", "Team:agent-integrations")

    for metric in aggregator.metrics("nutanix.vm.count"):
        category_tags = [t for t in metric.tags if t.startswith(("Environment:", "Team:"))]
        prefixed_tags = [t for t in category_tags if t.startswith("ntnx_")]
        assert not prefixed_tags, f"Category tags should not have ntnx_ prefix, found: {prefixed_tags}"


def test_category_tags_with_prefix_for_system_and_user_types(dd_run_check, aggregator, mock_instance, mock_http_get):
    instance = mock_instance.copy()
    instance['prefix_category_tags'] = True
    # Include both SYSTEM and USER types to test prefix behavior
    instance['resource_filters'] = [
        {"resource": "category", "property": "type", "patterns": ["^(SYSTEM|USER)$"]},
    ]

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric_has_tag("nutanix.vm.count", "ntnx_Environment:Testing")
    aggregator.assert_metric_has_tag("nutanix.vm.count", "ntnx_Team:agent-integrations")

    for metric in aggregator.metrics("nutanix.vm.count"):
        category_tags = [t for t in metric.tags if "Environment:" in t or "Team:" in t]
        unprefixed_tags = [t for t in category_tags if not t.startswith("ntnx_")]
        assert not unprefixed_tags, f"Category tags must have ntnx_ prefix, found without: {unprefixed_tags}"


RESOURCE_ID_METRICS = ("nutanix.cluster.count", "nutanix.host.count", "nutanix.vm.count")

# extId values of the cluster, host, and ubuntu-vm served by mock_http_get (see conftest.py).
CLUSTER_ID = "00064715-c043-5d8f-ee4b-176ec875554d"
HOST_ID = "d8787814-4fe8-4ba5-931f-e1ee31c294a6"
UBUNTU_VM_ID = "7b9d5b24-b99a-4c62-516c-0fe0c20411dd"


def test_resource_ids_not_collected_by_default(dd_run_check, aggregator, mock_instance, mock_http_get, datadog_agent):
    check = NutanixCheck('nutanix', {}, [mock_instance])
    dd_run_check(check)

    for metric_name in RESOURCE_ID_METRICS:
        assert aggregator.metrics(metric_name), f"{metric_name} was not emitted"
        for metric in aggregator.metrics(metric_name):
            id_tags = [t for t in metric.tags if t.startswith(("ntnx_cluster_id:", "ntnx_host_id:", "ntnx_vm_id:"))]
            assert not id_tags, f"{metric_name} should not have resource id tags by default, found: {id_tags}"

    # Id tags must not leak into the separate external-tags submission path either.
    datadog_agent.assert_external_tags(HOST_NAME, {'nutanix': HOST_TAGS})
    datadog_agent.assert_external_tags(UBUNTU_VM_NAME, {'nutanix': UBUNTU_VM_TAGS + [VM_HOST_NAME_TAG]})


def test_resource_ids_collected_when_enabled(dd_run_check, aggregator, mock_instance, mock_http_get, datadog_agent):
    instance = mock_instance.copy()
    instance['collect_resource_ids_as_tags'] = True

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric_has_tag("nutanix.cluster.count", f"ntnx_cluster_id:{CLUSTER_ID}")

    aggregator.assert_metric_has_tag("nutanix.host.count", f"ntnx_host_id:{HOST_ID}")
    aggregator.assert_metric_has_tag("nutanix.host.count", f"ntnx_cluster_id:{CLUSTER_ID}")

    aggregator.assert_metric_has_tag("nutanix.vm.count", f"ntnx_vm_id:{UBUNTU_VM_ID}")
    aggregator.assert_metric_has_tag("nutanix.vm.count", f"ntnx_cluster_id:{CLUSTER_ID}")

    # Id tags ride the shared tag list onto non-count metrics, not just the *.count gauges.
    aggregator.assert_metric_has_tag("nutanix.host.status", f"ntnx_host_id:{HOST_ID}")
    aggregator.assert_metric_has_tag("nutanix.vm.status", f"ntnx_vm_id:{UBUNTU_VM_ID}")

    # Id tags also propagate to host-level external tags (separate submission path).
    datadog_agent.assert_external_tags(
        HOST_NAME,
        {'nutanix': HOST_TAGS + [f"ntnx_cluster_id:{CLUSTER_ID}", f"ntnx_host_id:{HOST_ID}"]},
    )
    datadog_agent.assert_external_tags(
        UBUNTU_VM_NAME,
        {
            'nutanix': UBUNTU_VM_TAGS
            + [VM_HOST_NAME_TAG]
            + [f"ntnx_vm_id:{UBUNTU_VM_ID}", f"ntnx_host_id:{HOST_ID}", f"ntnx_cluster_id:{CLUSTER_ID}"]
        },
    )


def test_vm_placement_tags_are_host_tags_only(dd_run_check, aggregator, mock_instance, mock_http_get):
    # Metric tags switch on the next run after a VM migrates, but host tags only when the Agent next sends them, so
    # placement tags submitted both ways put the old and new host on the VM's series in between. The VM host tags
    # that carry them are asserted in test_resource_ids_collected_when_enabled.
    instance = mock_instance.copy()
    instance['collect_resource_ids_as_tags'] = True

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    placement_tags = {f"ntnx_host_name:{HOST_NAME}", f"ntnx_host_id:{HOST_ID}"}
    vm_metric_names = [name for name in aggregator.metric_names if name.startswith("nutanix.vm.")]
    assert vm_metric_names
    for name in vm_metric_names:
        for metric in aggregator.metrics(name):
            assert not placement_tags & set(metric.tags), f"{name} has {placement_tags & set(metric.tags)}"


def test_excluded_host_tags_stay_on_metrics_only(dd_run_check, aggregator, mock_instance, mock_http_get, datadog_agent):
    instance = mock_instance.copy()
    instance['collect_resource_ids_as_tags'] = True
    # `team` matches the `Team` category key; `NTNX_HOST_ID` matches the lowercase `ntnx_host_id` tag.
    instance['excluded_host_tags'] = ['ntnx_host_name', 'NTNX_HOST_ID', 'team']

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    excluded = {f"ntnx_host_name:{HOST_NAME}", "Team:agent-integrations"}
    # Listing the VM placement tags moves them onto VM metrics, which otherwise leave them out. Both metrics are
    # submitted after the host tags are set, so they would also catch the filter changing the list in place.
    for metric_name in ("nutanix.host.cpu.cores", "nutanix.vm.count"):
        for tag in excluded | {f"ntnx_host_id:{HOST_ID}"}:
            aggregator.assert_metric_has_tag(metric_name, tag)

    # The full host tag list is compared, so dropping anything beyond the listed keys also fails.
    datadog_agent.assert_external_tags(
        HOST_NAME,
        {'nutanix': [t for t in HOST_TAGS if t not in excluded] + [f"ntnx_cluster_id:{CLUSTER_ID}"]},
    )
    datadog_agent.assert_external_tags(
        UBUNTU_VM_NAME,
        {
            'nutanix': [t for t in UBUNTU_VM_TAGS if t not in excluded]
            + [f"ntnx_vm_id:{UBUNTU_VM_ID}", f"ntnx_cluster_id:{CLUSTER_ID}"]
        },
    )


def test_category_with_placement_tag_key_stays_on_vm_metrics(
    dd_run_check, aggregator, mock_instance, mock_http_get, mocker
):
    # With `prefix_category_tags`, a category keyed `host_name` has the same key as the placement tag VMs send as a
    # host tag only. It is a user's category, not the VM's placement, so it stays on VM metrics.
    instance = mock_instance.copy()
    instance['prefix_category_tags'] = True
    list_categories = InfrastructureMonitor._list_categories

    def rename_team_category(monitor):
        return [{**c, "key": "host_name"} if c.get("key") == "Team" else c for c in list_categories(monitor)]

    mocker.patch.object(InfrastructureMonitor, "_list_categories", rename_team_category)
    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    aggregator.assert_metric_has_tag("nutanix.vm.count", "ntnx_host_name:agent-integrations")


@pytest.mark.parametrize("excluded_key", ["env", "nutanix_env"])
def test_excluded_host_tags_match_keys_renamed_by_disable_generic_tags(
    dd_run_check, mock_instance, mock_http_get, datadog_agent, excluded_key
):
    # `disable_generic_tags` submits `env` as `nutanix_env`, the key users see in Datadog, so either spelling works.
    instance = mock_instance.copy()
    instance['disable_generic_tags'] = True
    instance['tags'] = ['env:production']
    instance['excluded_host_tags'] = [excluded_key]

    check = NutanixCheck('nutanix', {}, [instance])
    dd_run_check(check)

    datadog_agent.assert_external_tags(HOST_NAME, {'nutanix': HOST_TAGS})
    datadog_agent.assert_external_tags(UBUNTU_VM_NAME, {'nutanix': UBUNTU_VM_TAGS + [VM_HOST_NAME_TAG]})


def test_excluded_host_tags_warns_on_key_value_entries(dd_run_check, mock_instance, mock_http_get, caplog):
    instance = mock_instance.copy()
    instance['excluded_host_tags'] = ['ntnx_host_name:foo', 'team']

    check = NutanixCheck('nutanix', {}, [instance])
    with caplog.at_level(logging.WARNING):
        dd_run_check(check)

    warnings = [r.message for r in caplog.records if "these entries never match" in r.message]
    assert len(warnings) == 1
    assert "['ntnx_host_name:foo']" in warnings[0]


def test_invalid_hostname_transform_raises_error(dd_run_check, mock_instance):
    instance = mock_instance.copy()
    instance['hostname_transform'] = 'INVALID'
    check = NutanixCheck('nutanix', {}, [instance])

    with pytest.raises(Exception, match="hostname_transform"):
        dd_run_check(check)
