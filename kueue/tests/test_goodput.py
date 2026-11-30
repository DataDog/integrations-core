# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import copy
import csv
import json
import os
from collections import defaultdict

import pytest
from kubernetes.client.exceptions import ApiException

from datadog_checks.base.stubs import datadog_agent, tagger
from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.kueue import KueueCheck
from datadog_checks.kueue.goodput import (
    BADPUT_METRIC,
    FULLY_ADMITTED_METRIC,
    KUEUE_MESSAGE_CATEGORIES,
    KUEUE_REASON_CATEGORIES,
    Category,
    GoodputTracker,
    QueueKey,
    SchedulingState,
    aggregate,
    badput_by_reason,
    blocking_condition,
    classify,
    extract_gpu_type,
    flavor_gpu_type,
    normalize_reason,
    observe,
    pod_gpu_type,
    requested_gpu_type,
    requested_gpus,
    workload_points,
)

from .common import get_fixture_path
from .goodput_scenarios import SCENARIOS, Clock, run, workload

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def reset_persistent_cache():
    datadog_agent.reset()


def with_conditions(w, **conditions):
    """Set the status and reason of conditions of a Workload, adding the ones it does not have."""
    by_type = {c['type']: c for c in w['status']['conditions']}
    for type_, (status, reason) in conditions.items():
        if type_ in by_type:
            by_type[type_].update(status=status, reason=reason)
        else:
            w['status']['conditions'].append({'type': type_, 'status': status, 'reason': reason})
    return w


@pytest.mark.parametrize(
    ('w', 'expected'),
    [
        *(
            pytest.param(workload('w', state, 1, finished_at=0), expected, id=state)
            for state, expected in [
                ('pending_quota', SchedulingState.WAITING),
                ('quota_reserved', SchedulingState.WAITING),
                ('admitted_pods_pending', SchedulingState.WAITING),
                ('admitted_no_podsready', SchedulingState.READINESS_UNKNOWN),
                ('pending_no_podsready', SchedulingState.READINESS_UNKNOWN),
                ('running', SchedulingState.RUNNABLE),
                ('recovering', SchedulingState.RECOVERING),
                ('preempted', SchedulingState.PREEMPTED),
                ('finished', SchedulingState.FINISHED),
            ]
        ),
        pytest.param(workload('w', 'pending_quota', 1, active=False), SchedulingState.INACTIVE, id='inactive'),
        pytest.param(
            with_conditions(workload('w', 'running', 1), Admitted=('False', 'NoReservation')),
            SchedulingState.WAITING,
            id='pods_ready_without_admission',
        ),
        # Kueue evicts before it removes the admission, so `Admitted` and `PodsReady` can still be True for a moment.
        pytest.param(
            with_conditions(workload('w', 'running', 1), Evicted=('True', 'Preempted')),
            SchedulingState.PREEMPTED,
            id='evicted_by_preemption_while_pods_ready',
        ),
        pytest.param(
            with_conditions(workload('w', 'running', 1), Evicted=('True', 'PodsReadyTimeout')),
            SchedulingState.WAITING,
            id='evicted_while_pods_ready',
        ),
        # Kueue sets `Evicted=False` when it admits the Workload again.
        pytest.param(
            with_conditions(workload('w', 'running', 1), Evicted=('False', 'PodsReadyTimeout')),
            SchedulingState.RUNNABLE,
            id='admitted_again',
        ),
    ],
)
def test_classify(w, expected):
    assert classify(w) == expected


def with_spec(w, status=None, init_containers=None, pod_sets=()):
    """Add status fields, init containers on the first PodSet, or PodSets to a Workload."""
    w['status'].update(status or {})
    if init_containers:
        w['spec']['podSets'][0]['template']['spec']['initContainers'] = init_containers
    w['spec']['podSets'].extend(pod_sets)
    return w


WORKERS_POD_SET = {
    'name': 'workers',
    'count': 3,
    'template': {
        'spec': {
            'containers': [
                {'name': 'a', 'resources': {'requests': {'nvidia.com/gpu': '2'}}},
                {'name': 'b', 'resources': {'requests': {'cpu': '1'}}},
            ],
            # A regular init container only raises the request if it needs more than the app containers.
            'initContainers': [{'name': 'init', 'resources': {'limits': {'nvidia.com/gpu': 1}}}],
        }
    },
}
PARTIAL_ADMISSION = {'clusterQueue': 'a100-cq', 'podSetAssignments': [{'name': 'main', 'count': 4}]}


@pytest.mark.parametrize(
    ('w', 'expected'),
    [
        pytest.param(
            with_spec(workload('w', 'running', 4, pods=2), pod_sets=[WORKERS_POD_SET]), 2 * 4 + 3 * 2, id='pod_sets'
        ),
        # Kueue counts completed pods as ready; their GPUs are released, so only the pods still needed count.
        pytest.param(
            with_spec(workload('w', 'running', 3, pods=2), {'reclaimablePods': [{'name': 'main', 'count': 1}]}),
            3,
            id='reclaimable',
        ),
        pytest.param(
            with_spec(workload('w', 'running', 3, pods=2), {'reclaimablePods': [{'name': 'other', 'count': 2}]}),
            6,
            id='reclaimable_other_pod_set',
        ),
        pytest.param(
            with_spec(workload('w', 'running', 3, pods=2), {'reclaimablePods': [{'name': 'main', 'count': 5}]}),
            0,
            id='more_reclaimable_than_pods',
        ),
        # max(app 1 + sidecar 1, sidecar 1 + warmup 4)
        pytest.param(
            with_spec(
                workload('w', 'running', 1),
                init_containers=[
                    {'name': 'sidecar', 'restartPolicy': 'Always', 'resources': {'limits': {'nvidia.com/gpu': 1}}},
                    {'name': 'warmup', 'resources': {'limits': {'nvidia.com/gpu': 4}}},
                ],
            ),
            5,
            id='sidecars_and_init_peak',
        ),
        # Kueue admitted 4 of the 8 pods the spec asks for, and the Workload runs with those.
        pytest.param(
            with_spec(workload('w', 'running', 2, pods=8), {'admission': PARTIAL_ADMISSION}), 8, id='partial_admission'
        ),
        pytest.param(
            with_spec(
                workload('w', 'running', 2, pods=8),
                {'admission': PARTIAL_ADMISSION, 'reclaimablePods': [{'name': 'main', 'count': 1}]},
            ),
            6,
            id='partial_admission_reclaimable',
        ),
    ],
)
def test_requested_gpus(w, expected):
    assert requested_gpus(w) == expected


def test_completing_workload_is_not_badput():
    # Kueue reports `WaitForRecovery` for a few seconds while the pods of a completing Workload terminate.
    clock = Clock()
    tracker = GoodputTracker(monotonic=clock.monotonic, wall=clock.wall)
    tracker.update([workload('w', 'running', 2)])
    clock.t = 15
    contributions = tracker.update([workload('w', 'recovering', 2)])
    assert [(c.category, c.gpu_seconds) for c in contributions] == [(Category.FULLY_ADMITTED, 30)]
    clock.t = 30
    assert tracker.update([workload('w', 'finished', 2, finished_at=17)]) == []


def test_finished_workload_with_all_pods_reclaimable_closes_its_last_interval():
    clock = Clock()
    tracker = GoodputTracker(monotonic=clock.monotonic, wall=clock.wall)
    tracker.update([workload('w', 'running', 2, pods=2)])
    clock.t = 15
    done = workload('w', 'finished', 2, pods=2, finished_at=7)
    done['status']['reclaimablePods'] = [{'name': 'main', 'count': 2}]
    contributions = tracker.update([done])
    assert [(c.category, c.gpu_seconds) for c in contributions] == [(Category.FULLY_ADMITTED, 4 * 7)]


def test_requested_gpus_rejects_unparseable_quantity():
    w = workload('w', 'running', '1k')
    with pytest.raises(ValueError):
        requested_gpus(w)


def make_tracker():
    clock = Clock()
    return clock, GoodputTracker(monotonic=clock.monotonic, wall=clock.wall)


def test_unparseable_workload_is_skipped_not_guessed():
    clock, tracker = make_tracker()
    bad = workload('bad', 'pending_quota', 'many')
    tracker.update([bad, workload('ok', 'pending_quota', 1)])
    clock.t = 10
    contributions = tracker.update([bad, workload('ok', 'pending_quota', 1)])
    assert [c.name for c in contributions] == ['team-a/ok']


def test_non_gpu_workloads_are_ignored():
    clock, tracker = make_tracker()
    tracker.update([workload('cpu', 'pending_quota', 0)])
    clock.t = 10
    assert tracker.update([workload('cpu', 'pending_quota', 0)]) == []


def test_disappeared_workload_is_dropped_without_contribution():
    clock, tracker = make_tracker()
    tracker.update([workload('w', 'running', 4)])
    clock.t = 10
    assert tracker.update([]) == []
    assert tracker.previous == {}
    clock.t = 20
    # Reappearing (for example with the same UID after a restore) is a new baseline.
    assert tracker.update([workload('w', 'running', 4)]) == []


def test_finished_time_is_clamped_to_the_interval():
    clock, tracker = make_tracker()
    tracker.update([workload('w', 'running', 1)])
    clock.t = 10
    # A Finished time in the future (clock skew) does not extend the interval,
    # and one in the past does not make it negative.
    assert tracker.update([workload('w', 'finished', 1, finished_at=30)])[0].seconds == 10
    tracker.update([workload('v', 'running', 1)])
    clock.t = 20
    assert tracker.update([workload('v', 'finished', 1, finished_at=-50)])[0].seconds == 0


def test_non_positive_interval_is_skipped():
    clock, tracker = make_tracker()
    clock.t = 10
    tracker.update([workload('w', 'pending_quota', 4)])
    clock.t = 10
    assert tracker.update([workload('w', 'pending_quota', 4)]) == []


def test_aggregate_reports_both_totals_per_queue():
    clock, tracker = make_tracker()
    tracker.update([workload('w', 'pending_quota', 4)])
    clock.t = 10
    totals = aggregate(tracker.update([workload('w', 'pending_quota', 4)]))
    assert totals[QueueKey('team-a', 'gpu', None)] == (40, 0)
    assert totals[QueueKey('team-a', 'gpu', None)].goodput == 0


@pytest.mark.parametrize('scenario', SCENARIOS, ids=[s.name for s in SCENARIOS])
def test_scenario(scenario):
    polls, totals = run(scenario)
    for t, expected, actual in polls:
        assert actual == expected, f'poll t={t}'
    assert totals == scenario.expected_queues


class FakeKubernetesAPIClient:
    def __init__(self, *snapshots, flavors=None):
        self.snapshots = list(snapshots)
        self.flavors = flavors or {}

    def list_workloads(self, namespace=None):
        snapshot = self.snapshots.pop(0)
        if isinstance(snapshot, Exception):
            raise snapshot
        return snapshot

    def list_resource_flavors(self):
        if isinstance(self.flavors, Exception):
            raise self.flavors
        return self.flavors


def goodput_check(instance, *snapshots, flavors=None, **config):
    check = KueueCheck('kueue', {}, [{**instance, 'collect_scheduling_goodput': True, **config}])
    check.kube_client = FakeKubernetesAPIClient(*snapshots, flavors=flavors)
    clock = Clock()
    check.goodput.monotonic = clock.monotonic
    check.goodput.wall = clock.wall
    return check, clock


# The node labels of ResourceFlavors, as `list_resource_flavors` returns them: the GPU model is the
# `nvidia.com/gpu.product` label that the NVIDIA GPU Feature Discovery sets on the nodes.
FLAVORS = {
    'default-flavor': {},
    'a100-flavor': {'nvidia.com/gpu.product': 'NVIDIA-A100-SXM4-80GB', 'cloud.example/pool': 'gpu'},
    'h100-flavor': {'nvidia.com/gpu.product': 'NVIDIA-H100-80GB-HBM3'},
    'unlabeled-flavor': {'cloud.example/pool': 'gpu'},
}


def admitted_on(w, *gpu_flavors, cpu_flavor='default-flavor'):
    """Assign flavors to an admitted Workload: one PodSet per GPU flavor, each with a CPU flavor as Kueue sets."""
    w['status']['admission']['podSetAssignments'] = [
        {'name': f'ps{i}', 'flavors': {'cpu': cpu_flavor, 'nvidia.com/gpu': flavor}, 'count': 1}
        for i, flavor in enumerate(gpu_flavors)
    ]
    return w


A100_TAGS = [
    'job_scheduler:kueue',
    'kube_namespace:team-a',
    'kueue_local_queue:gpu',
    'kueue_cluster_queue:a100-cq',
    'job_scheduler_queue:a100-cq',
]


def test_check_submits_one_series_per_workload(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    tagger.set_tags(
        {
            # The pending Workload has no admission, so its ClusterQueue comes from the tagger.
            'kubernetes_kueue_queue://localqueue/team-a/gpu': [
                'kueue_local_queue:gpu',
                'kueue_cluster_queue:a100-cq',
            ],
        }
    )
    snapshot = [admitted_on(workload('run', 'running', 8), 'a100-flavor'), workload('wait', 'pending_quota', 4)]
    # Autodiscovery copies the tags of the controller pod into the instance tags, such as its `kube_namespace`; the
    # series leave them off.
    check, clock = goodput_check(
        instance, snapshot, snapshot, flavors=FLAVORS, tags=['kube_namespace:kueue-system', 'pod_name:kueue-0']
    )

    dd_run_check(check)
    aggregator.assert_metric(BADPUT_METRIC, count=0)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, count=0)

    clock.t = 15
    dd_run_check(check)
    # One series per Workload, in GPU-hours: 4 GPUs waiting and 8 GPUs running over 15 seconds. Each Workload also
    # submits the other metric as 0, so that the goodput of any group is defined.
    wait_tags = [*A100_TAGS, 'kueue_workload:wait', 'job_scheduler_workload:wait']
    run_tags = [*A100_TAGS, 'kueue_workload:run', 'job_scheduler_workload:run', 'gpu_type:a100']
    badput_tags = [*wait_tags, 'reason:quota_or_capacity', 'scheduler_reason:WaitingForQuota']
    aggregator.assert_metric(BADPUT_METRIC, value=60 / 3600, tags=badput_tags, metric_type=aggregator.COUNT, count=1)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, value=0, tags=wait_tags, count=1)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, value=120 / 3600, tags=run_tags, count=1)
    aggregator.assert_metric(BADPUT_METRIC, value=0, tags=run_tags, count=1)
    # Nothing else: one series per Workload and metric.
    assert len(aggregator.metrics(BADPUT_METRIC)) == 2
    assert len(aggregator.metrics(FULLY_ADMITTED_METRIC)) == 2
    # The goodput metrics are shared by the scheduler integrations, so they are documented in the GPU integration.
    gpu_metadata = os.path.join(os.path.dirname(__file__), '..', '..', 'gpu', 'metadata.csv')
    with open(gpu_metadata) as f:
        metadata = {row['metric_name']: row for row in csv.DictReader(f)}
    aggregator.assert_metrics_using_metadata({**get_metadata_metrics(), **metadata}, check_submission_type=True)


def test_check_goodput_is_off_by_default(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    check = KueueCheck('kueue', {}, [instance])
    snapshot = [workload('run', 'running', 8)]
    check.kube_client = FakeKubernetesAPIClient(snapshot, snapshot)
    dd_run_check(check)
    dd_run_check(check)
    aggregator.assert_metric(BADPUT_METRIC, count=0)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, count=0)


def test_check_goodput_without_workload_events(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    snapshot = [workload('run', 'running', 8)]
    check, clock = goodput_check(instance, snapshot, snapshot, collect_workload_events=False)
    dd_run_check(check)
    clock.t = 15
    dd_run_check(check)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, value=120 / 3600, count=1)
    assert not aggregator.events


@pytest.mark.parametrize('failure', ['workload_api', 'scrape'])
def test_check_failure_resets_baseline(dd_run_check, aggregator, instance, mock_http_response, failure):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    snapshot = [workload('run', 'running', 8)]
    if failure == 'workload_api':
        check, clock = goodput_check(instance, snapshot, RuntimeError('API down'), snapshot, snapshot)
    else:
        # A failed scrape stops the run before the Workloads are listed.
        check, clock = goodput_check(instance, snapshot, snapshot, snapshot)

    dd_run_check(check)
    clock.t = 15
    if failure == 'workload_api':
        dd_run_check(check)
    else:
        mock_http_response(status_code=500)
        with pytest.raises(Exception):
            dd_run_check(check)
        mock_http_response(file_path=get_fixture_path('metrics.txt'))
    clock.t = 600
    dd_run_check(check)
    # The 585s around the failed poll were not observed and are not attributed.
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, count=0)
    clock.t = 615
    dd_run_check(check)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, value=120 / 3600, count=1)


def test_check_follower_tracks_state_without_submitting(dd_run_check, aggregator, instance, mock_http_response):
    mock_http_response(file_path=get_fixture_path('metrics_follower.txt'))
    snapshot = [workload('run', 'running', 8)]
    check, clock = goodput_check(instance, snapshot, snapshot, snapshot)

    dd_run_check(check)
    clock.t = 15
    dd_run_check(check)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, count=0)

    # Once promoted, the first poll submits the interval since the last follower poll, not since its own baseline.
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    clock.t = 30
    dd_run_check(check)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, value=120 / 3600, count=1)


@pytest.mark.parametrize(
    'state, condition, expected',
    [
        pytest.param(
            SchedulingState.WAITING, {'reason': 'WaitingForQuota'}, 'quota_or_capacity', id='structured_quota'
        ),
        pytest.param(SchedulingState.WAITING, {'reason': 'WaitForStart'}, 'startup_or_system', id='pods_not_ready'),
        # Without the UnadmittedWorkloadsObservability feature gate, Kueue v0.18 only reports `Pending`.
        pytest.param(
            SchedulingState.WAITING,
            {
                'reason': 'Pending',
                'message': "couldn't assign flavors to pod set main: insufficient unused quota for nvidia.com/gpu in "
                'flavor a100, 2 more needed',
            },
            'quota_or_capacity',
            id='pending_quota_message',
        ),
        pytest.param(
            SchedulingState.WAITING,
            {'reason': 'Pending', 'message': 'something new'},
            'other_or_unknown',
            id='other_or_unknown',
        ),
        pytest.param(SchedulingState.WAITING, None, 'other_or_unknown', id='no_condition'),
        pytest.param(SchedulingState.PREEMPTED, {'reason': 'InClusterQueue'}, 'preemption_or_reclaim', id='preempted'),
        pytest.param(SchedulingState.RUNNABLE, None, None, id='not_badput'),
    ],
)
def test_normalize_reason(state, condition, expected):
    assert normalize_reason(state, condition) == expected


def test_badput_is_split_by_reason():
    clock = Clock()
    tracker = GoodputTracker(monotonic=clock.monotonic, wall=clock.wall)
    snapshot = [
        workload('quota', 'pending_quota', 4),
        workload('max', 'pending_max_quota', 16),
        workload('pods', 'admitted_pods_pending', 2),
        workload('run', 'running', 8),
    ]
    tracker.update(snapshot)
    clock.t = 10
    reasons = badput_by_reason(tracker.update(snapshot))
    assert reasons[QueueKey('team-a', 'gpu', None)] == {
        ('quota_or_capacity', 'WaitingForQuota'): 40,
        ('quota_or_capacity', 'ExceedsMaxQuota'): 160,
    }
    assert reasons[QueueKey('team-a', 'gpu', 'a100-cq')] == {('startup_or_system', 'WaitForStart'): 20}


def test_check_goodput_failure_does_not_fail_the_run(
    dd_run_check, aggregator, instance, mock_http_response, caplog, mocker
):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    snapshot = [workload('wait', 'pending_quota', 4)]
    check, clock = goodput_check(instance, snapshot, snapshot, snapshot)
    dd_run_check(check)
    assert check.goodput.previous

    clock.t = 15
    original_update = check.goodput.update
    check.goodput.update = mocker.Mock(side_effect=RuntimeError('bug'))
    events = mocker.spy(check, 'collect_workload_events_from_api')
    with caplog.at_level('WARNING'):
        dd_run_check(check)
    assert check.goodput.previous is None
    assert 'Cannot collect Kueue scheduling goodput: bug' in caplog.text
    # Workload events still ran on the same run.
    events.assert_called_once()

    check.goodput.update = original_update
    clock.t = 30
    dd_run_check(check)
    # After the failure the next run only sets a new baseline.
    aggregator.assert_metric(BADPUT_METRIC, count=0)


@pytest.mark.parametrize(
    ('state', 'eviction', 'reason', 'category'),
    [
        # Evicted while `Admitted` and `PodsReady` are still True for a moment: the eviction explains the wait.
        ('running', 'PodsReadyTimeout', 'PodsReadyTimeout', 'startup_or_system'),
        ('running', 'ClusterQueueStopped', 'ClusterQueueStopped', 'configuration_or_request'),
        # Kueue keeps `Evicted=True` until it admits the Workload again; once it waits for quota, that is the reason.
        ('pending_quota', 'PodsReadyTimeout', 'WaitingForQuota', 'quota_or_capacity'),
    ],
)
def test_evicted_workload_reason(state, eviction, reason, category):
    w = with_conditions(workload('w', state, 1), Evicted=('True', eviction))
    condition = blocking_condition(w, SchedulingState.WAITING)
    assert (condition['reason'], normalize_reason(SchedulingState.WAITING, condition)) == (reason, category)


def test_per_workload_series_sum_to_the_right_totals_for_any_grouping():
    """18 Workloads in 3 queues, some at the same time and some at different times, each waiting then running.

    Summing the per-Workload points by queue, by reason, by Workload, or all of them, must give the GPU-hours computed
    from each Workload's own timeline, as a query that sums the series by any tag would.
    """
    queues = ['a100-cq', 'h100-cq', 'l4-cq']
    # Waiting for admission checks, or admitted with pods not ready yet: two different reasons.
    waiting_states = {'quota_reserved': 'startup_or_system', 'admitted_pods_pending': 'startup_or_system'}
    # name -> (queue, GPUs, waiting state, created poll, admitted poll, finished poll), in 10-second polls.
    timelines = {
        f'w{i}': (queues[i % 3], 1 + i % 4, list(waiting_states)[i % 2], i % 5, i % 5 + 1 + i % 3, i % 5 + 3 + i % 4)
        for i in range(18)
    }
    clock = Clock()
    tracker = GoodputTracker(monotonic=clock.monotonic, wall=clock.wall)
    sums = defaultdict(float)
    for poll in range(12):
        clock.t = poll * 10
        snapshot = []
        for name, (queue, gpus, waiting, created, admitted, finished) in timelines.items():
            if poll < created:
                continue
            if poll >= finished:
                # Finished exactly at the poll: the last interval runs until then.
                snapshot.append(workload(name, 'finished', gpus, cluster_queue=queue, finished_at=finished * 10))
            elif poll >= admitted:
                snapshot.append(workload(name, 'running', gpus, cluster_queue=queue))
            else:
                snapshot.append(workload(name, waiting, gpus, cluster_queue=queue))
        for metric, value, tags in workload_points(tracker.update(snapshot)):
            assert sum(t.startswith('kueue_workload:') for t in tags) == 1
            tag = dict(t.split(':', 1) for t in tags)
            sums[(metric, 'queue', tag['kueue_cluster_queue'])] += value
            assert tag['job_scheduler_workload'] == tag['kueue_workload']
            sums[(metric, 'workload', tag['kueue_workload'])] += value
            sums[(metric, 'total', None)] += value
            if 'reason' in tag:
                sums[(metric, 'reason', tag['reason'])] += value

    expected = defaultdict(float)
    for name, (queue, gpus, waiting, created, admitted, finished) in timelines.items():
        badput = gpus * (admitted - created) * 10 / 3600
        fully_admitted = gpus * (finished - admitted) * 10 / 3600
        for key in (('queue', queue), ('workload', name), ('total', None)):
            expected[(BADPUT_METRIC, *key)] += badput
            expected[(FULLY_ADMITTED_METRIC, *key)] += fully_admitted
        expected[(BADPUT_METRIC, 'reason', waiting_states[waiting])] += badput
    assert sums.keys() == expected.keys()
    for key in expected:
        assert sums[key] == pytest.approx(expected[key]), key


def test_cluster_queue_is_kept_once_known():
    clock = Clock()
    tracker = GoodputTracker(monotonic=clock.monotonic, wall=clock.wall)
    tracker.update([workload('w', 'running', 2)])
    clock.t = 10
    # Requeued: no admission any longer, and the tagger cannot resolve the LocalQueue.
    tracker.update([workload('w', 'pending_quota', 2)])
    clock.t = 20
    contributions = tracker.update([workload('w', 'pending_quota', 2)])
    assert [c.queue for c in contributions] == [QueueKey('team-a', 'gpu', 'a100-cq')]


def test_check_warns_once_when_the_cluster_queue_is_unknown(
    dd_run_check, aggregator, instance, mock_http_response, caplog
):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    snapshot = [workload('wait', 'pending_quota', 4)]
    check, clock = goodput_check(instance, *[snapshot] * 4)
    with caplog.at_level('WARNING'):
        # Right after the Agent starts the tagger may not know the LocalQueue yet, so the first polls don't warn.
        for t in (0, 15):
            clock.t = t
            dd_run_check(check)
        assert 'is unknown' not in caplog.text
        for t in (30, 45):
            clock.t = t
            dd_run_check(check)
    assert caplog.text.count('the ClusterQueue of 1 GPU Workloads that are not admitted yet is unknown') == 1
    # Its badput is still submitted, with the LocalQueue but without a ClusterQueue tag.
    aggregator.assert_metric_has_tag(BADPUT_METRIC, 'kueue_local_queue:gpu')
    assert not any(
        tag.startswith(('kueue_cluster_queue:', 'job_scheduler_queue:'))
        for stub in aggregator.metrics(BADPUT_METRIC)
        for tag in stub.tags
    )


def test_cpu_tail_after_gpu_pods_complete_counts_no_gpu_time():
    # The GPU pods completed and are reclaimable while a CPU-only PodSet still runs: the Workload needs no GPU.
    def with_cpu_pod_set(state, reclaimable):
        w = workload('w', state, 2, pods=2, finished_at=40 if state == 'finished' else None)
        w['spec']['podSets'].append(
            {'name': 'cpu', 'count': 1, 'template': {'spec': {'containers': [{'name': 'c', 'resources': {}}]}}}
        )
        if reclaimable:
            w['status']['reclaimablePods'] = [{'name': 'main', 'count': 2}]
        return w

    clock, tracker = make_tracker()
    tracker.update([with_cpu_pod_set('running', False)])
    clock.t = 15
    # The last GPU interval still counts the GPUs of the previous poll.
    contributions = tracker.update([with_cpu_pod_set('running', True)])
    assert [(c.category, c.gpu_seconds) for c in contributions] == [(Category.FULLY_ADMITTED, 4 * 15)]
    clock.t = 30
    assert tracker.update([with_cpu_pod_set('running', True)]) == []
    clock.t = 45
    assert tracker.update([with_cpu_pod_set('finished', True)]) == []


def test_check_submits_nothing_without_pods_ready(dd_run_check, aggregator, instance, mock_http_response):
    # Without `waitForPodsReady`, Workloads never get `PodsReady`: only the waits could be counted, and every group
    # that ever waited would report a goodput of 0.
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    without_pods_ready = [workload('run', 'admitted_no_podsready', 2), workload('wait', 'pending_no_podsready', 2)]
    with_pods_ready = [workload('run', 'running', 2), workload('wait', 'pending_quota', 2)]
    check, clock = goodput_check(instance, without_pods_ready, without_pods_ready, with_pods_ready, with_pods_ready)
    dd_run_check(check)
    clock.t = 15
    dd_run_check(check)
    aggregator.assert_metric(BADPUT_METRIC, count=0)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, count=0)

    # Once a Workload reports `PodsReady`, the check submits again.
    for t in (30, 45):
        clock.t = t
        dd_run_check(check)
    aggregator.assert_metric(
        FULLY_ADMITTED_METRIC, value=30 / 3600, tags=[*A100_TAGS, 'kueue_workload:run', 'job_scheduler_workload:run']
    )


def test_check_submits_nothing_for_short_workloads_without_pods_ready(
    dd_run_check, aggregator, instance, mock_http_response, caplog
):
    # Without `waitForPodsReady`, a Workload that waits, then runs and finishes within one poll interval is never
    # seen admitted twice in a row, but its waits must not be submitted as a goodput of 0 either.
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    finished = workload('w', 'admitted_no_podsready', 2)
    finished['status']['conditions'].append(workload('w', 'finished', 2, finished_at=40)['status']['conditions'][-1])
    polls = [
        [workload('w', 'pending_no_podsready', 2)],
        [workload('w', 'pending_no_podsready', 2)],
        [workload('w', 'admitted_no_podsready', 2)],
        [finished],
    ]
    check, clock = goodput_check(instance, *polls)
    with caplog.at_level('WARNING'):
        for t in (0, 15, 30, 45):
            clock.t = t
            dd_run_check(check)
    aggregator.assert_metric(BADPUT_METRIC, count=0)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, count=0)
    assert caplog.text.count('Enable waitForPodsReady') == 1


# The Workload below is one of a kind cluster running Kueue v0.20.7 with `waitForPodsReady`, with GPU requests instead
# of the CPU ones of the cluster. `job-r-low` was preempted and waits for quota again (`Evicted=True`,
# `QuotaReserved=False` with `WaitingForQuota`).
def kind_workloads():
    with open(get_fixture_path('workloads/kind_v0_20.json')) as f:
        return {w['metadata']['name'].rsplit('-', 1)[0]: w for w in json.load(f)}


def badput_tags(contributions):
    """Return the tags of the badput points, which hold the reason and GPU type."""
    return [tags for metric, value, tags in workload_points(contributions) if metric == BADPUT_METRIC and value]


def test_kind_preemption_is_tagged_preempted_until_the_scheduler_admits_again():
    clock, tracker = make_tracker()
    preempted = kind_workloads()['job-r-low']
    assert classify(preempted) == SchedulingState.PREEMPTED
    tracker.update([preempted])
    clock.t = 10
    [contribution] = tracker.update([preempted])
    [tags] = badput_tags([contribution])
    # The raw reason is the one of the `Preempted` condition, not the `WaitingForQuota` of the requeue.
    assert {'reason:preemption_or_reclaim', 'scheduler_reason:InClusterQueue'} <= set(tags)

    # Kueue admits it again: `Evicted` becomes False, and the pods are not ready yet, so the badput continues, but it
    # is not a preemption wait any longer.
    readmitted = copy.deepcopy(preempted)
    readmitted['status']['admission'] = {'clusterQueue': 'cq-main', 'podSetAssignments': []}
    readmitted['status']['conditions'] = [
        {'type': 'QuotaReserved', 'status': 'True', 'reason': 'QuotaReserved'},
        {'type': 'Evicted', 'status': 'False', 'reason': 'QuotaReserved'},
        {'type': 'Admitted', 'status': 'True', 'reason': 'Admitted'},
        {'type': 'PodsReady', 'status': 'False', 'reason': 'WaitForStart'},
    ]
    clock.t = 20
    [wait] = tracker.update([readmitted])
    clock.t = 30
    [after_admission] = tracker.update([readmitted])
    assert wait.cause == 'preemption_or_reclaim'
    assert (after_admission.category, after_admission.cause) == (Category.BADPUT, 'startup_or_system')


def test_kind_quota_exhausted_is_tagged_with_the_reason_and_the_gpu_type():
    clock, tracker = make_tracker()
    pending = copy.deepcopy(kind_workloads()['job-r-low'])
    # A new Workload, not an evicted one: Kueue only reports that it cannot reserve quota.
    pending['status']['conditions'] = [
        c for c in pending['status']['conditions'] if c['type'] in ('QuotaReserved', 'PodsReady')
    ]
    tracker.update([pending])
    clock.t = 10
    [contribution] = tracker.update([pending])

    [tags] = badput_tags([contribution])
    assert {'reason:quota_or_capacity', 'scheduler_reason:WaitingForQuota', 'gpu_type:a100'} <= set(tags)


@pytest.mark.parametrize(
    ('label', 'expected'),
    [
        ('NVIDIA-A100-SXM4-80GB', 'a100'),
        ('NVIDIA-H100-80GB-HBM3', 'h100'),
        ('NVIDIA-A10G', 'a10'),
        ('NVIDIA-L40S', 'l40'),
        ('Tesla-T4', 't4'),
        ('NVIDIA-GeForce-RTX-4090', 'rtx_4090'),
        ('AMD-Instinct-MI300X', 'mi300x'),
        ('something-else', None),
        ('', None),
        (None, None),
    ],
)
def test_extract_gpu_type(label, expected):
    assert extract_gpu_type(label) == expected


def affinity(*terms):
    return {
        'affinity': {
            'nodeAffinity': {
                'requiredDuringSchedulingIgnoredDuringExecution': {
                    'nodeSelectorTerms': [
                        {'matchExpressions': [{'key': 'nvidia.com/gpu.product', 'operator': 'In', 'values': values}]}
                        for values in terms
                    ]
                }
            }
        }
    }


@pytest.mark.parametrize(
    ('pod_spec', 'expected'),
    [
        pytest.param({}, None, id='unconstrained'),
        pytest.param({'nodeSelector': {'nvidia.com/gpu.product': 'NVIDIA-A100-SXM4-80GB'}}, 'a100', id='selector'),
        pytest.param({'nodeSelector': {'disktype': 'ssd'}}, None, id='other_selector'),
        pytest.param(affinity(['NVIDIA-H100-80GB-HBM3']), 'h100', id='affinity'),
        pytest.param(affinity(['NVIDIA-A100-SXM4-40GB', 'NVIDIA-A100-SXM4-80GB']), 'a100', id='same_model_values'),
        pytest.param(affinity(['NVIDIA-A100-SXM4-80GB'], ['NVIDIA-A100-SXM4-40GB']), 'a100', id='same_model_terms'),
        pytest.param(affinity(['NVIDIA-A100-SXM4-80GB', 'NVIDIA-H100-80GB-HBM3']), None, id='several_models'),
        pytest.param(affinity(['NVIDIA-A100-SXM4-80GB'], ['NVIDIA-H100-80GB-HBM3']), None, id='different_terms'),
    ],
)
def test_pod_gpu_type(pod_spec, expected):
    assert pod_gpu_type(pod_spec) == expected


def test_requested_gpu_type_ignores_non_gpu_pod_sets():
    gpu = {
        'containers': [{'resources': {'limits': {'nvidia.com/gpu': 1}}}],
        'nodeSelector': {'nvidia.com/gpu.product': 'NVIDIA-H100'},
    }
    cpu = {'containers': [{'resources': {'requests': {'cpu': 1}}}]}
    other = {
        'containers': [{'resources': {'limits': {'nvidia.com/gpu': 1}}}],
        'nodeSelector': {'nvidia.com/gpu.product': 'NVIDIA-A100'},
    }

    def with_pod_sets(*specs):
        return {
            'spec': {'podSets': [{'name': f'ps{i}', 'count': 1, 'template': {'spec': s}} for i, s in enumerate(specs)]}
        }

    assert requested_gpu_type(with_pod_sets(gpu, cpu)) == 'h100'
    assert requested_gpu_type(with_pod_sets(gpu, other)) is None
    assert requested_gpu_type(with_pod_sets(cpu)) is None


@pytest.mark.parametrize(
    ('flavors', 'expected'),
    [
        pytest.param(['a100-flavor'], 'a100', id='one_flavor'),
        pytest.param(['a100-flavor', 'a100-flavor'], 'a100', id='same_model_in_several_pod_sets'),
        pytest.param(['a100-flavor', 'h100-flavor'], None, id='different_models'),
        pytest.param(['unlabeled-flavor'], None, id='flavor_without_the_label'),
        pytest.param(['missing-flavor'], None, id='flavor_not_in_the_list'),
        pytest.param(['a100-flavor', 'missing-flavor'], None, id='one_flavor_not_in_the_list'),
        pytest.param([], None, id='no_assignment'),
    ],
)
def test_flavor_gpu_type(flavors, expected):
    assert flavor_gpu_type(admitted_on(workload('w', 'running', 4), *flavors), FLAVORS) == expected


def test_flavor_gpu_type_only_reads_the_flavors_of_gpu_resources():
    w = admitted_on(workload('w', 'running', 4), 'a100-flavor', cpu_flavor='h100-flavor')
    assert flavor_gpu_type(w, FLAVORS) == 'a100'
    # A Workload that is not admitted has no flavors.
    assert flavor_gpu_type(workload('w', 'pending_quota', 4), FLAVORS) is None


def test_gpu_type_comes_from_the_flavors_once_admitted_and_is_kept():
    clock, tracker = make_tracker()
    # Pending: nothing says the model, so the tag is unset.
    pending = workload('w', 'pending_quota', 4)
    tracker.update([pending], None, FLAVORS)
    clock.t = 10
    [unset] = tracker.update([pending], None, FLAVORS)
    assert unset.gpu_type is None
    assert not any(tag.startswith('gpu_type:') for tag in badput_tags([unset])[0])

    # Admitted on an A100 flavor.
    admitted = admitted_on(workload('w', 'running', 4), 'a100-flavor')
    clock.t = 20
    tracker.update([admitted], None, FLAVORS)
    clock.t = 30
    [known] = tracker.update([admitted], None, FLAVORS)
    assert known.gpu_type == 'a100'

    # The flavors briefly cannot be listed: the series keep the model.
    clock.t = 40
    [kept] = tracker.update([admitted], None, {})
    assert kept.gpu_type == 'a100'
    fully_admitted = [
        tags for metric, value, tags in workload_points([kept]) if metric == FULLY_ADMITTED_METRIC and value
    ]
    assert 'gpu_type:a100' in fully_admitted[0]

    # Admitted again on flavors of two models: the Workload has no single model, so the old one is not kept.
    mixed = admitted_on(workload('w', 'running', 4), 'a100-flavor', 'h100-flavor')
    clock.t = 50
    tracker.update([mixed], None, FLAVORS)
    clock.t = 60
    [unset_again] = tracker.update([mixed], None, FLAVORS)
    assert unset_again.gpu_type is None


def test_flavors_win_over_the_pod_requirements_and_the_requirements_are_the_fallback():
    selector = {'nvidia.com/gpu.product': 'NVIDIA-H100-80GB-HBM3'}
    w = admitted_on(workload('w', 'running', 4), 'a100-flavor')
    w['spec']['podSets'][0]['template']['spec']['nodeSelector'] = selector
    assert observe(w, None, FLAVORS).gpu_type == 'a100'
    assert observe(w, None, {}).gpu_type == 'h100'
    # Flavors that tell nothing fall back as well.
    assert observe(admitted_on(w, 'unlabeled-flavor'), None, FLAVORS).gpu_type == 'h100'


def gpu_types(aggregator):
    return {
        tag.split(':', 1)[1]
        for metric in aggregator.metrics(FULLY_ADMITTED_METRIC)
        for tag in metric.tags
        if tag.startswith('gpu_type:')
    }


def test_check_forbidden_resource_flavors_warn_once_and_keep_the_pod_requirements(
    dd_run_check, aggregator, instance, mock_http_response, caplog
):
    mock_http_response(file_path=get_fixture_path('metrics.txt'))
    w = admitted_on(workload('run', 'running', 8), 'a100-flavor')
    w['spec']['podSets'][0]['template']['spec']['nodeSelector'] = {'nvidia.com/gpu.product': 'NVIDIA-H100-80GB-HBM3'}
    snapshot = [w]
    check, clock = goodput_check(instance, snapshot, snapshot, snapshot, flavors=ApiException(status=403))
    with caplog.at_level('WARNING'):
        for t in (0, 15, 30):
            clock.t = t
            dd_run_check(check)

    assert caplog.text.count('Cannot list Kueue ResourceFlavors') == 1
    assert 'resourceflavors' in caplog.text
    # The check did not fail, and the model comes from the `nodeSelector`.
    assert gpu_types(aggregator) == {'h100'}


@pytest.mark.parametrize(
    ('reason', 'expected'),
    [
        ('WaitingForQuota', 'quota_or_capacity'),
        ('ExceedsMaxQuota', 'quota_or_capacity'),
        ('NoMatchingFlavor', 'placement_or_topology'),
        ('TopologyPlacementFailed', 'placement_or_topology'),
        ('WaitingForPreemptedWorkloads', 'preemption_or_reclaim'),
        ('Misconfigured', 'configuration_or_request'),
        ('Suspended', 'other_or_unknown'),
        ('PendingEvaluation', 'other_or_unknown'),
        ('WaitingForPodsReady', 'startup_or_system'),
        ('DRAResourcesUnresolved', 'other_or_unknown'),
        ('UnrecordableResourceUsage', 'other_or_unknown'),
        ('SomethingNew', 'other_or_unknown'),
    ],
)
def test_every_quota_reserved_reason_of_the_design_doc_is_normalized(reason, expected):
    assert (
        normalize_reason(SchedulingState.WAITING, {'type': 'QuotaReserved', 'status': 'False', 'reason': reason})
        == expected
    )


GENERAL_CATEGORIES = {
    'quota_or_capacity',
    'placement_or_topology',
    'configuration_or_request',
    'preemption_or_reclaim',
    'startup_or_system',
    'other_or_unknown',
}


def test_the_reason_mapping_only_uses_the_six_general_categories():
    assert set(KUEUE_REASON_CATEGORIES.values()) <= GENERAL_CATEGORIES
    assert {category for _, category in KUEUE_MESSAGE_CATEGORIES} <= GENERAL_CATEGORIES
