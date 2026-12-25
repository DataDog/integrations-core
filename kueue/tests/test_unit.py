# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json
from unittest.mock import Mock

import pytest

from datadog_checks.base.stubs import datadog_agent, tagger
from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.base.utils.http_exceptions import HTTPClientStatusError
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.kueue import KueueCheck
from datadog_checks.kueue.check import OTHER_RESOURCE_NAME, RESOURCE_NAME_MAP
from datadog_checks.kueue.kube_client import KubernetesAPIClient
from datadog_checks.kueue.metrics import LOCAL_QUEUE_METRIC_MAP, METRIC_MAP, RESOURCE_METRIC_MAP

from .common import EXPECTED_METRIC_TAGS, UNIT_METRICS, get_fixture_path

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def reset_persistent_cache():
    datadog_agent.reset()


def test_mapped_metrics_are_in_metadata():
    mapped_metrics = set()
    mapped_metrics.update(metadata_metric_name(metric_name) for metric_name in METRIC_MAP.values())
    mapped_metrics.update(metadata_metric_name(metric_name) for metric_name in LOCAL_QUEUE_METRIC_MAP.values())

    resource_names = {OTHER_RESOURCE_NAME, *RESOURCE_NAME_MAP.values()}
    for metric_name in RESOURCE_METRIC_MAP.values():
        mapped_metrics.update(
            metadata_metric_name(f'{metric_name}.{resource_name}') for resource_name in resource_names
        )

    metadata_metrics = {base_metric_name(metric) for metric in get_metadata_metrics()}
    assert mapped_metrics.issubset(metadata_metrics)


def metadata_metric_name(metric_name):
    if isinstance(metric_name, dict):
        metric_name = metric_name['name']

    return f'kueue.{metric_name}'


def base_metric_name(metric_name):
    for suffix in ('.bucket', '.count', '.sum'):
        if metric_name.endswith(suffix):
            return metric_name[: -len(suffix)]

    return metric_name


def test_check(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))

    check = KueueCheck('kueue', {}, [{**instance, 'collect_workload_events': False}])
    dd_run_check(check)
    dd_run_check(check)

    for metric in UNIT_METRICS:
        aggregator.assert_metric(metric)
        aggregator.assert_metric_has_tag(metric, 'test:tag')

    aggregator.assert_metric_has_tag('kueue.cluster_queue.resource_usage.other', 'resource:example.com/fpga')
    assert 'resource:nvidia.com/gpu' not in get_metric_tags(aggregator, 'kueue.cluster_queue.resource_usage.gpu')

    for metric, tags in EXPECTED_METRIC_TAGS.items():
        for tag in tags:
            aggregator.assert_metric_has_tag(metric, tag)
    aggregator.assert_metrics_using_metadata(
        get_metadata_metrics(),
        check_submission_type=True,
        check_symmetric_inclusion=True,
    )


def test_queue_tagger_tags(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    tagger.set_tags(
        {
            'kubernetes_kueue_queue://clusterqueue//cluster-queue': ['cluster_queue_tag:value'],
            'kubernetes_kueue_queue://localqueue/default/user-queue': ['local_queue_tag:value'],
            'kueue_resource_flavor://default-flavor': ['resource_flavor_tag:value'],
        }
    )

    check = KueueCheck('kueue', {}, [{**instance, 'collect_workload_events': False}])
    dd_run_check(check)

    aggregator.assert_metric_has_tag('kueue.pending_workloads', 'cluster_queue_tag:value')
    aggregator.assert_metric_has_tag('kueue.cluster_queue.resource_usage.gpu', 'cluster_queue_tag:value')
    aggregator.assert_metric_has_tag('kueue.cluster_queue.resource_usage.gpu', 'resource_flavor_tag:value')
    aggregator.assert_metric_has_tag('kueue.local_queue.pending_workloads', 'local_queue_tag:value')
    aggregator.assert_metric_has_tag('kueue.local_queue.resource_reservation.cpu', 'local_queue_tag:value')
    aggregator.assert_metric_has_tag('kueue.local_queue.resource_usage.cpu', 'local_queue_tag:value')
    tagger.assert_called('kubernetes_kueue_queue://clusterqueue//cluster-queue', tagger.ORCHESTRATOR)
    tagger.assert_called('kubernetes_kueue_queue://localqueue/default/user-queue', tagger.ORCHESTRATOR)
    tagger.assert_called('kueue_resource_flavor://default-flavor', tagger.ORCHESTRATOR)


@pytest.mark.parametrize(
    'metric, queue_tags',
    [
        pytest.param('kueue.unadmitted_workloads', [], id='cluster_queue'),
        pytest.param(
            'kueue.local_queue.unadmitted_workloads',
            ['kueue_local_queue:user-queue', 'namespace:default'],
            id='local_queue',
        ),
    ],
)
def test_unadmitted_workloads(metric, queue_tags, dd_run_check, aggregator, instance, mock_http_response):
    """Workloads blocked by Topology Aware Scheduling are counted per queue under their `underlying_cause`."""
    mock_http_response(file_path=get_fixture_path('metrics.txt'))

    check = KueueCheck('kueue', {}, [{**instance, 'collect_workload_events': False}])
    dd_run_check(check)

    common_tags = [
        *instance['tags'],
        f'endpoint:{instance["openmetrics_endpoint"]}',
        'kueue_cluster_queue:cluster-queue',
        'reason:NoReservation',
        'replica_role:leader',
        *queue_tags,
    ]
    aggregator.assert_metric(
        metric,
        value=2,
        tags=[*common_tags, 'underlying_cause:TopologyPlacementFailed'],
        metric_type=aggregator.GAUGE,
    )
    aggregator.assert_metric(
        metric,
        value=1,
        tags=[*common_tags, 'underlying_cause:WaitingForQuota'],
        metric_type=aggregator.GAUGE,
    )


def test_queue_tagger_tags_are_scoped(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    tagger.set_tags(
        {
            'kubernetes_kueue_queue://clusterqueue//cluster-queue': ['cluster_queue_tag:value'],
        }
    )

    check = KueueCheck('kueue', {}, [{**instance, 'collect_workload_events': False}])
    dd_run_check(check)

    go_goroutines_tags = get_metric_tags(aggregator, 'kueue.go.goroutines')
    local_queue_tags = get_metric_tags(aggregator, 'kueue.local_queue.pending_workloads')
    assert 'cluster_queue_tag:value' not in go_goroutines_tags
    assert 'local_queue_tag:value' not in local_queue_tags


def test_resource_name_map(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    instance = {
        **instance,
        'resource_name_map': {
            'example.com/fpga': 'fpga',
            'nvidia.com/gpu': 'custom_gpu',
        },
    }

    check = KueueCheck('kueue', {}, [{**instance, 'collect_workload_events': False}])
    dd_run_check(check)

    aggregator.assert_metric('kueue.cluster_queue.resource_usage.cpu')
    aggregator.assert_metric('kueue.cluster_queue.resource_usage.gpu')
    aggregator.assert_metric('kueue.cluster_queue.resource_usage.memory')
    aggregator.assert_metric('kueue.cluster_queue.resource_usage.fpga')
    aggregator.assert_metric('kueue.cluster_queue.resource_usage.custom_gpu', count=0)
    aggregator.assert_metric_has_tag('kueue.cluster_queue.resource_usage.fpga', 'test:tag')
    aggregator.assert_metric_has_tag('kueue.cluster_queue.resource_usage.fpga', 'kueue_cluster_queue:cluster-queue')
    aggregator.assert_metric_has_tag('kueue.cluster_queue.resource_usage.fpga', 'kueue_resource_flavor:default-flavor')
    aggregator.assert_metric_has_tag('kueue.cluster_queue.resource_usage.fpga', 'replica_role:leader')


def test_follower_samples_are_dropped(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics_follower.txt'))

    check = KueueCheck('kueue', {}, [{**instance, 'collect_workload_events': False}])
    dd_run_check(check)

    aggregator.assert_metric('kueue.build_info')
    aggregator.assert_metric('kueue.go.goroutines')
    aggregator.assert_metric('kueue.controller.runtime.active_workers')
    aggregator.assert_metric('kueue.pending_workloads', count=0)
    aggregator.assert_metric('kueue.cluster_queue.resource_usage.cpu', count=0)
    replica_role_metrics = {
        metric.name
        for name in aggregator.metric_names
        for metric in aggregator.metrics(name)
        if any(tag.startswith('replica_role:') for tag in metric.tags)
    }
    assert not replica_role_metrics
    aggregator.assert_metrics_using_metadata(get_metadata_metrics(), check_submission_type=True)


def test_collect_follower_metrics(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics_follower.txt'))

    check = KueueCheck('kueue', {}, [{**instance, 'collect_workload_events': False, 'collect_follower_metrics': True}])
    dd_run_check(check)

    aggregator.assert_metric_has_tag('kueue.pending_workloads', 'replica_role:follower')
    aggregator.assert_metric_has_tag('kueue.cluster_queue.resource_usage.cpu', 'replica_role:follower')


def test_empty_instance(dd_run_check):
    with pytest.raises(
        Exception,
        match='openmetrics_endpoint\\n  Field required',
    ):
        check = KueueCheck('kueue', {}, [{}])
        dd_run_check(check)


def test_workload_events_config_can_be_parsed_before_check(instance):
    check = KueueCheck('kueue', {}, [instance])

    check._parse_workload_events_config()

    assert check.collect_workload_events is True


@pytest.mark.parametrize('namespace', [None, 'default'])
@pytest.mark.parametrize('status', [404, 403])
def test_workload_api_version_fallback(namespace, status, fake_http, mocker):
    server = 'http://127.0.0.1:1'
    config = {
        'current-context': 'local',
        'contexts': [{'name': 'local', 'context': {'cluster': 'local'}}],
        'clusters': [{'name': 'local', 'cluster': {'server': server}}],
    }
    mocker.patch('datadog_checks.base.utils.kube_client.create_http_client', return_value=fake_http)
    prefix = f'{server}/apis/kueue.x-k8s.io'
    suffix = '/workloads' if namespace is None else f'/namespaces/{namespace}/workloads'
    preferred, legacy = f'{prefix}/v1beta2{suffix}', f'{prefix}/v1beta1{suffix}'
    items = [{'metadata': {'name': 'workload'}}]
    fake_http.register_response('GET', preferred, FakeHTTPResponse(status_code=status))
    fake_http.register_response('GET', legacy, FakeHTTPResponse(json_result={'items': items}))

    client = KubernetesAPIClient(kube_config_dict=config)
    if status == 404:
        assert client.list_workloads(namespace) == items
        assert [request.url for request in fake_http.requests] == [preferred, legacy]
    else:
        with pytest.raises(HTTPClientStatusError) as exc:
            client.list_workloads(namespace)
        assert exc.value.response.status_code == 403
        assert [request.url for request in fake_http.requests] == [preferred]


class FakeKubernetesAPIClient:
    def __init__(self, *workload_snapshots):
        self.workload_snapshots = list(workload_snapshots)
        self.list_workloads_namespaces = []

    def list_workloads(self, namespace=None):
        self.list_workloads_namespaces.append(namespace)
        return self.workload_snapshots.pop(0)


def load_workloads(name):
    with open(get_fixture_path(f'workloads/{name}.json')) as f:
        return json.load(f)


def with_namespace(workloads, namespace):
    workloads = json.loads(json.dumps(workloads))
    for workload in workloads:
        workload['metadata']['namespace'] = namespace
    return workloads


def with_uid(workloads, uid):
    workloads = json.loads(json.dumps(workloads))
    for workload in workloads:
        workload['metadata']['uid'] = uid
    return workloads


def without_admission(workloads):
    workloads = json.loads(json.dumps(workloads))
    for workload in workloads:
        workload['status'].pop('admission', None)
    return workloads


def with_pending_reason(workloads, reason):
    workloads = json.loads(json.dumps(workloads))
    for workload in workloads:
        condition = next(
            condition for condition in workload['status']['conditions'] if condition['type'] == 'QuotaReserved'
        )
        condition['reason'] = reason
    return workloads


def as_flavor_migration_eviction(workloads):
    """Rewrite the preemption eviction as Kueue's flavor-migration eviction, whose message looks alike."""
    workloads = json.loads(json.dumps(workloads))
    for workload in workloads:
        conditions = []
        for condition in workload['status']['conditions']:
            if condition['type'] in ('Preempted', 'Finished'):
                continue
            if condition['type'] == 'Evicted':
                condition['reason'] = 'FlavorMigration'
                condition['message'] = (
                    'Evicted to accommodate a workload (UID: migrating-workload-uid) due to migration to '
                    'more favorable resource flavor'
                )
            conditions.append(condition)
        workload['status']['conditions'] = conditions
    return workloads


def test_workload_events_suppress_first_poll(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(load_workloads('admitted'))

    dd_run_check(check)

    assert not aggregator.events


@pytest.mark.parametrize(
    ('spec', 'priority_class'),
    [
        ({'priorityClassName': 'v1beta1'}, 'v1beta1'),
        ({'priorityClassName': 'v1beta1', 'priorityClassRef': {'name': 'v1beta2'}}, 'v1beta2'),
    ],
)
def test_workload_event_tags_priority_class(instance, spec, priority_class):
    check = KueueCheck('kueue', {}, [instance])

    tags = check.workload_event_tags('admitted', {'spec': spec}, None)

    assert f'kueue_workload_priority_class:{priority_class}' in tags


def test_workload_events_transitions(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    tagger.reset()
    tagger.set_tags(
        {
            'kubernetes_kueue_queue://clusterqueue//default': ['cluster_queue_tag:value'],
            'kubernetes_kueue_queue://localqueue/team-a/gpu': ['local_queue_tag:value'],
            'kueue_workload://team-a/training-job': ['workload_tag:value'],
        }
    )
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(load_workloads('pending'), load_workloads('admitted'))

    dd_run_check(check)
    dd_run_check(check)

    expected_tags = [
        'kube_namespace:team-a',
        'job_scheduler:kueue',
        'job_scheduler_workload:training-job',
        'job_scheduler_queue:default',
        'kueue_workload:training-job',
        'kueue_workload_uid:workload-uid',
        'kueue_local_queue:gpu',
        'kueue_cluster_queue:default',
        'kueue_workload_priority:100',
        'kueue_workload_priority_class:high',
        'cluster_queue_tag:value',
        'local_queue_tag:value',
        'workload_tag:value',
    ]
    aggregator.assert_event(
        'Workload team-a/training-job quota reserved. Quota reserved in ClusterQueue default',
        source_type_name='kueue',
        tags=[*expected_tags, 'kueue_transition:quota_reserved', 'kueue_workload_event_index:0'],
    )
    aggregator.assert_event(
        'Workload team-a/training-job admitted. The workload is admitted Queued wait time was 8s.',
        source_type_name='kueue',
        tags=[*expected_tags, 'kueue_transition:admitted', 'kueue_workload_event_index:1'],
    )
    aggregator.assert_event(
        'Workload team-a/training-job running. All pods are ready',
        source_type_name='kueue',
        tags=[*expected_tags, 'kueue_transition:running', 'kueue_workload_event_index:2'],
    )


def test_workload_events_omit_instance_tags(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(load_workloads('pending'), load_workloads('admitted'))

    dd_run_check(check)
    dd_run_check(check)

    aggregator.assert_metric_has_tag('kueue.go.goroutines', 'test:tag')
    assert aggregator.events
    for event in aggregator.events:
        assert 'test:tag' not in event['tags']
        assert any(tag.startswith('kueue_workload:') for tag in event['tags'])


def test_workload_events_no_duplicates(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(
        load_workloads('pending'),
        load_workloads('admitted'),
        load_workloads('admitted'),
    )

    dd_run_check(check)
    dd_run_check(check)
    dd_run_check(check)

    aggregator.assert_event('Workload team-a/training-job admitted.', count=1, exact_match=False)


def test_workload_event_index_is_monotonic_per_workload(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(
        load_workloads('pending'),
        load_workloads('admitted'),
        load_workloads('evicted'),
        with_uid(load_workloads('admitted'), 'other-workload-uid'),
    )

    dd_run_check(check)
    dd_run_check(check)

    assert event_indexes(aggregator, 'workload-uid') == [0, 1, 2]

    dd_run_check(check)

    assert event_indexes(aggregator, 'workload-uid') == [0, 1, 2, 3, 4]

    dd_run_check(check)

    assert event_indexes(aggregator, 'other-workload-uid') == [0, 1, 2, 3]
    assert event_indexes(aggregator, 'workload-uid') == [0, 1, 2, 3, 4]


def test_workload_event_index_persists_across_restart(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(load_workloads('pending'), load_workloads('admitted'))

    dd_run_check(check)
    dd_run_check(check)

    assert event_indexes(aggregator, 'workload-uid') == [0, 1, 2]
    assert check._workload_event_index['workload-uid'] == 3

    # A restart is a new check. The persistent cache is what carries the index.
    restarted = KueueCheck('kueue', {}, [instance])
    restarted.kube_client = FakeKubernetesAPIClient(load_workloads('admitted'), load_workloads('evicted'))
    aggregator.reset()

    dd_run_check(restarted)
    assert not aggregator.events

    dd_run_check(restarted)

    assert event_indexes(aggregator, 'workload-uid') == [3, 4]


def test_workload_event_index_ignores_invalid_cache_entries(instance):
    check = KueueCheck('kueue', {}, [instance])
    check.write_persistent_cache(
        'workload_event_index',
        json.dumps({'good-uid': 4, 'negative-uid': -1, 'text-uid': '3'}),
    )
    check.log.warning = Mock()

    assert check.next_workload_event_index('good-uid') == 4
    assert check.next_workload_event_index('negative-uid') == 0
    check.log.warning.assert_called_once_with('Ignored %d invalid Kueue workload event index cache entries', 2)

    check.log.warning.reset_mock()
    check.next_workload_event_index('good-uid')
    check.log.warning.assert_not_called()


def test_workload_event_index_prunes_absent_workloads(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(
        load_workloads('pending'),
        load_workloads('admitted'),
        [],
    )

    dd_run_check(check)
    dd_run_check(check)

    assert 'workload-uid' in check._workload_event_index

    dd_run_check(check)

    assert check._workload_event_index == {}
    assert check.read_persistent_cache('workload_event_index') == '{}'


@pytest.mark.parametrize('reason', ['Pending', 'Inadmissible'])
def test_workload_events_pending(reason, dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    pending_workloads = with_pending_reason(load_workloads('pending'), reason)
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient([], pending_workloads, pending_workloads)

    dd_run_check(check)
    dd_run_check(check)
    dd_run_check(check)

    assert_event_has_tags(
        aggregator,
        'Workload team-a/training-job pending. Waiting for quota',
        ['kueue_transition:pending', f'kueue_pending_reason:{reason}'],
        event_type='kueue.workload.pending',
        alert_type='warning',
    )
    aggregator.assert_event('Workload team-a/training-job pending.', count=1, exact_match=False)


def test_workload_events_created_for_new_workload(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(
        load_workloads('pending'),
        with_uid(load_workloads('admitted'), 'new-workload-uid'),
    )

    dd_run_check(check)
    dd_run_check(check)

    assert_event_has_tags(
        aggregator,
        'Workload team-a/training-job created.',
        ['kueue_workload_uid:new-workload-uid', 'kueue_transition:created'],
        event_type='kueue.workload.created',
        alert_type='info',
    )
    assert_event_has_tags(
        aggregator,
        'Workload team-a/training-job admitted.',
        ['kueue_workload_uid:new-workload-uid', 'kueue_transition:admitted'],
    )


def test_workload_events_evicted_and_finished(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    tagger.reset()
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(load_workloads('admitted'), load_workloads('evicted'))

    dd_run_check(check)
    dd_run_check(check)

    expected_evicted_tags = [
        'kube_namespace:team-a',
        'job_scheduler:kueue',
        'job_scheduler_workload:training-job',
        'job_scheduler_queue:default',
        'kueue_workload:training-job',
        'kueue_workload_uid:workload-uid',
        'kueue_local_queue:gpu',
        'kueue_transition:evicted',
        'kueue_workload_priority:100',
        'kueue_workload_priority_class:high',
        'kueue_cluster_queue:default',
        'kueue_eviction_reason:Preempted',
        'kueue_preemption_reason:InClusterQueue',
        'kueue_preempted_by:preempting-workload-uid',
        'kueue_workload_event_index:0',
    ]
    aggregator.assert_event(
        'Workload team-a/training-job evicted. Preempted to accommodate a workload '
        '(UID: preempting-workload-uid, JobUID: preempting-job-uid) due to prioritization in the ClusterQueue; '
        'preemptor path: /default; preemptee path: /default Eviction reason: Preempted. '
        'Preemption reason: InClusterQueue.',
        alert_type='warning',
        tags=expected_evicted_tags,
    )
    aggregator.assert_event(
        'Workload team-a/training-job finished. Reached expected number of succeeded pods Finished reason: Succeeded.',
        alert_type='info',
    )


def test_workload_events_flavor_migration_is_not_tagged_as_preemption(
    dd_run_check, aggregator, instance, mock_http_response
):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    tagger.reset()
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(
        load_workloads('admitted'), as_flavor_migration_eviction(load_workloads('evicted'))
    )

    dd_run_check(check)
    dd_run_check(check)

    assert_event_has_tags(
        aggregator,
        'Workload team-a/training-job evicted.',
        ['kueue_eviction_reason:FlavorMigration'],
        alert_type='warning',
    )
    evicted_event = next(event for event in aggregator.events if 'evicted.' in event['msg_text'])
    preemption_tags = [
        tag for tag in evicted_event['tags'] if tag.startswith(('kueue_preempted_by:', 'kueue_preemption_reason:'))
    ]
    assert not preemption_tags


def test_workload_events_evicted_uses_previous_admission(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    tagger.set_tags(
        {
            'kubernetes_kueue_queue://clusterqueue//default': ['cluster_queue_tag:value'],
        }
    )
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(
        load_workloads('admitted'),
        without_admission(load_workloads('evicted')),
    )

    dd_run_check(check)
    dd_run_check(check)

    assert_event_has_tags(
        aggregator,
        'Workload team-a/training-job evicted.',
        ['kueue_cluster_queue:default', 'cluster_queue_tag:value'],
    )


def replica_metrics(replica_role: str | None) -> str:
    labels = 'cluster_queue="default",status="active"'
    if replica_role:
        labels += f',replica_role="{replica_role}"'
    return f'# TYPE kueue_pending_workloads gauge\nkueue_pending_workloads{{{labels}}} 0\n'


def test_workload_events_not_submitted_by_follower(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics_follower.txt'))
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(load_workloads('pending'), load_workloads('admitted'))

    dd_run_check(check)
    dd_run_check(check)

    assert not aggregator.events
    assert check.kube_client.list_workloads_namespaces == [None, None]


@pytest.mark.parametrize('replica_role', ['leader', 'standalone', None])
def test_workload_events_submitted_by_event_source(
    replica_role, dd_run_check, aggregator, instance, mock_http_response
):
    mock_http_response(content=replica_metrics(replica_role))
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(load_workloads('pending'), load_workloads('admitted'))

    dd_run_check(check)
    dd_run_check(check)

    aggregator.assert_event('Workload team-a/training-job admitted.', count=1, exact_match=False)


def test_promoted_leader_with_stale_follower_series(dd_run_check, aggregator, instance, mock_http_response):
    """A replica promoted to leader keeps exporting the series it recorded as a follower."""
    mock_http_response(file_path=get_fixture_path('metrics_promoted_leader.txt'))
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(load_workloads('pending'), load_workloads('admitted'))

    dd_run_check(check)
    dd_run_check(check)

    aggregator.assert_metric_has_tag('kueue.finished_workloads.count', 'replica_role:leader')
    assert 'replica_role:follower' not in get_metric_tags(aggregator, 'kueue.finished_workloads.count')
    aggregator.assert_event('Workload team-a/training-job admitted.', count=1, exact_match=False)


def test_workload_events_state_kept_across_follower_to_leader_switch(
    dd_run_check, aggregator, instance, mock_http_response
):
    check = KueueCheck('kueue', {}, [instance])
    check.kube_client = FakeKubernetesAPIClient(
        # Follower run: seeds the state.
        load_workloads('pending'),
        # Follower run: the admission transitions must update the state without being submitted.
        load_workloads('admitted'),
        # First leader run: only the eviction is new. Skipping polling or re-seeding on promotion would either
        # resubmit the admission transitions or submit nothing.
        load_workloads('evicted'),
    )

    mock_http_response(content=replica_metrics('follower'))
    dd_run_check(check)
    dd_run_check(check)

    assert not aggregator.events

    mock_http_response(content=replica_metrics('leader'))
    dd_run_check(check)

    aggregator.assert_event('Workload team-a/training-job evicted.', count=1, exact_match=False)
    aggregator.assert_event('Workload team-a/training-job admitted.', count=0, exact_match=False)
    aggregator.assert_event('Workload team-a/training-job created.', count=0, exact_match=False)


def test_workload_events_namespace_filter(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    check = KueueCheck(
        'kueue',
        {},
        [
            {
                **instance,
                'workload_events_namespaces': ['default'],
            }
        ],
    )
    check.kube_client = FakeKubernetesAPIClient(
        with_namespace(load_workloads('pending'), 'default'),
        with_namespace(load_workloads('admitted'), 'default'),
    )

    dd_run_check(check)
    dd_run_check(check)

    assert_event_has_tags(
        aggregator,
        'Workload default/training-job admitted.',
        ['kube_namespace:default'],
    )
    assert check.kube_client.list_workloads_namespaces == ['default', 'default']


def assert_event_has_tags(aggregator, msg_text, tags, **kwargs):
    for event in aggregator.events:
        if msg_text not in event['msg_text']:
            continue
        if not set(tags).issubset(event['tags']):
            continue
        for name, value in kwargs.items():
            if event[name] != value:
                break
        else:
            return

    raise AssertionError(f'No event matching {msg_text!r} with tags {tags!r}')


def event_indexes(aggregator, workload_uid):
    indexes = []
    for event in aggregator.events:
        tags = event.get('tags') or []
        if f'kueue_workload_uid:{workload_uid}' not in tags:
            continue
        index_tags = [tag for tag in tags if tag.startswith('kueue_workload_event_index:')]
        assert len(index_tags) == 1, event
        indexes.append(int(index_tags[0].split(':', 1)[1]))
    return indexes


def get_metric_tags(aggregator, metric_name):
    return {tag for metric in aggregator.metrics(metric_name) for tag in metric.tags}
