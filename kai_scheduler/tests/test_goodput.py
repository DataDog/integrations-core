# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import csv
import os
from collections import defaultdict
from datetime import datetime, timezone

import pytest

from datadog_checks.kai_scheduler import KaiSchedulerCheck
from datadog_checks.kai_scheduler.goodput import (
    BADPUT_METRIC,
    FULLY_ADMITTED_METRIC,
    GPU_FRACTION_ANNOTATION,
    PODGROUP_ANNOTATION,
    GoodputCollector,
    GoodputTracker,
    OwnerStatus,
    QueueKey,
    SchedulingState,
    aggregate,
    badput_by_reason,
    classify,
    extract_gpu_type,
    job_status,
    normalize_reason,
    pod_gpu_type,
    pod_gpus,
    workload_points,
)
from datadog_checks.kai_scheduler.podgroup_events import LAST_EVICTION_ANNOTATION, LAST_START_ANNOTATION

from .common import get_fixture_path

pytestmark = pytest.mark.unit
ACTIVE_JOB = OwnerStatus(finished_at=None)

START = '2026-11-11T10:00:00Z'
EVICTED = '2026-11-11T10:05:00Z'


def podgroup(
    name='pg', queue='team-a', min_member=1, last_start=None, last_eviction=None, unschedulable=None, owner_job=None
):
    annotations = {}
    if last_start:
        annotations[LAST_START_ANNOTATION] = last_start
    if last_eviction:
        annotations[LAST_EVICTION_ANNOTATION] = last_eviction
    status = {}
    if unschedulable:
        status['schedulingConditions'] = [
            {
                'type': 'UnschedulableOnNodePool',
                'status': 'True',
                'nodePool': 'default',
                'reasons': [{'reason': unschedulable, 'message': 'no room'}],
            }
        ]
    metadata = {'name': name, 'namespace': 'ns', 'uid': f'{name}-uid', 'annotations': annotations}
    if owner_job:
        metadata['ownerReferences'] = [{'apiVersion': 'batch/v1', 'kind': 'Job', 'name': owner_job}]
    return {
        'metadata': metadata,
        'spec': {'queue': queue, 'minMember': min_member},
        'status': status,
    }


def pod(group='pg', phase='Running', gpus=1, deleting=False, finished_at=None, fraction=None, index=0):
    metadata = {'name': f'{group}-{index}', 'namespace': 'ns', 'annotations': {PODGROUP_ANNOTATION: group}}
    if deleting:
        metadata['deletionTimestamp'] = '2026-11-11T10:06:00Z'
    if fraction:
        metadata['annotations'][GPU_FRACTION_ANNOTATION] = fraction
    status = {'phase': phase}
    if finished_at:
        status['containerStatuses'] = [{'state': {'terminated': {'finishedAt': finished_at}}}]
    return {
        'metadata': metadata,
        'spec': {'containers': [{'name': 'main', 'resources': {'limits': {'nvidia.com/gpu': gpus}} if gpus else {}}]},
        'status': status,
    }


class Clock:
    def __init__(self, start=0.0, wall_start=1794391200.0):  # 2026-11-11T10:00:00Z
        self.now = start
        self.wall_start = wall_start

    def monotonic(self):
        return self.now

    def wall(self):
        return self.wall_start + self.now


def tracker():
    clock = Clock()
    return GoodputTracker(monotonic=clock.monotonic, wall=clock.wall), clock


def totals(contributions):
    return {
        queue.queue: (round(t.badput, 3), round(t.fully_admitted, 3)) for queue, t in aggregate(contributions).items()
    }


def badput_tags(contributions):
    """Return the tags of the badput points, which hold the reason and GPU type."""
    return [tags for metric, value, tags in workload_points(contributions) if metric == BADPUT_METRIC and value]


def collector_with(instance, mocker, client):
    mocker.patch('datadog_checks.kai_scheduler.goodput.KubernetesAPIClient', return_value=client)
    check = KaiSchedulerCheck('kai_scheduler', {}, [instance])
    check.load_configuration_models()
    collector = GoodputCollector(check, None, 'kai-scheduler')
    clock = Clock()
    collector.tracker.monotonic, collector.tracker.wall = clock.monotonic, clock.wall
    return check, collector, clock


WAITING = SchedulingState.WAITING
RESTARTED = '2026-11-11T10:07:00Z'


@pytest.mark.parametrize(
    'pg, pods, owner, expected',
    [
        pytest.param(podgroup(), [pod(phase='Pending')], None, (WAITING, 'PodsPending'), id='pending'),
        pytest.param(
            podgroup(),
            [pod(), pod(phase='Pending', index=1)],
            None,
            (WAITING, 'PartiallyRunning'),
            id='partial_min_member_1',
        ),
        pytest.param(podgroup(), [pod(), pod(index=1)], None, (SchedulingState.RUNNABLE, None), id='all_running'),
        pytest.param(podgroup(min_member=2), [pod()], None, (WAITING, 'PartiallyRunning'), id='below_min_member'),
        pytest.param(podgroup(), [pod(deleting=True)], None, (WAITING, 'PodsPending'), id='running_but_deleting'),
        # The node stopped reporting the pod: it is not known to run, but it still holds its GPUs.
        pytest.param(
            podgroup(), [pod(), pod(phase='Unknown', index=1)], None, (WAITING, 'PartiallyRunning'), id='unknown_pod'
        ),
        pytest.param(
            podgroup(),
            [pod(phase='Succeeded'), pod(index=1)],
            None,
            (SchedulingState.RUNNABLE, None),
            id='completed_and_running',
        ),
        # Kueue counts succeeded pods as ready; here a pending pod keeps the PodGroup waiting.
        pytest.param(
            podgroup(),
            [pod(phase='Succeeded'), pod(phase='Pending', index=1)],
            None,
            (WAITING, 'PodsPending'),
            id='completed_and_pending',
        ),
        # A gang with `minMember` 4 whose first two ranks finished keeps running fully admitted, while every active
        # pod runs.
        pytest.param(
            podgroup(min_member=4),
            [pod(phase='Succeeded'), pod(phase='Succeeded', index=1), pod(index=2), pod(index=3)],
            None,
            (SchedulingState.RUNNABLE, None),
            id='completed_ranks_count_towards_min_member',
        ),
        pytest.param(
            podgroup(min_member=4),
            [pod(phase='Succeeded'), pod(phase='Succeeded', index=1), pod(index=2), pod(phase='Pending', index=3)],
            None,
            (WAITING, 'PartiallyRunning'),
            id='completed_ranks_with_a_pending_rank',
        ),
        pytest.param(
            podgroup(),
            [pod(phase='Succeeded'), pod(phase='Failed', index=1)],
            None,
            (SchedulingState.FINISHED, None),
            id='done',
        ),
        pytest.param(podgroup(), [], None, (SchedulingState.NO_PODS, None), id='no_pods'),
        pytest.param(
            podgroup(unschedulable='OverLimit'), [pod(phase='Pending')], None, (WAITING, 'OverLimit'), id='kai_reason'
        ),
        pytest.param(
            podgroup(last_start=START, last_eviction=EVICTED),
            [pod(phase='Pending')],
            None,
            (SchedulingState.PREEMPTED, 'Evicted'),
            id='evicted_after_last_start',
        ),
        # Started again after the eviction: back to waiting until its pods run, then runnable.
        pytest.param(
            podgroup(last_start=RESTARTED, last_eviction=EVICTED),
            [pod(phase='Pending')],
            None,
            (WAITING, 'PodsPending'),
            id='started_again_pending',
        ),
        pytest.param(
            podgroup(last_start=RESTARTED, last_eviction=EVICTED),
            [pod()],
            None,
            (SchedulingState.RUNNABLE, None),
            id='started_again_running',
        ),
        pytest.param(podgroup(), [pod(phase='Failed')], ACTIVE_JOB, (WAITING, 'NoPods'), id='failed_pod_job_retries'),
        # Without a known owner, a completed pod means the PodGroup is done.
        pytest.param(
            podgroup(), [pod(phase='Failed')], None, (SchedulingState.FINISHED, None), id='failed_pod_unknown_owner'
        ),
        pytest.param(
            podgroup(),
            [],
            OwnerStatus(finished_at=None, suspended=True),
            (SchedulingState.INACTIVE, None),
            id='suspended_job_without_pods',
        ),
    ],
)
def test_classify(pg, pods, owner, expected):
    assert classify(pg, pods, owner) == expected


FAILED_JOB = {
    'status': {'conditions': [{'type': 'Failed', 'status': 'True', 'lastTransitionTime': '2026-11-11T10:00:20Z'}]}
}


@pytest.mark.parametrize(
    'job, expected',
    [
        pytest.param(FAILED_JOB, OwnerStatus(finished_at=1794391220.0), id='failed'),
        pytest.param(
            {
                'status': {
                    'conditions': [{'type': 'Complete', 'status': 'True', 'lastTransitionTime': '2026-11-11T10:00:20Z'}]
                }
            },
            OwnerStatus(finished_at=1794391220.0),
            id='complete',
        ),
        pytest.param({'status': {'active': 1}}, ACTIVE_JOB, id='still_running'),
        pytest.param(
            {'spec': {'suspend': True}, 'status': {}}, OwnerStatus(finished_at=None, suspended=True), id='suspended'
        ),
        pytest.param(None, OwnerStatus(finished_at=1794391200.0), id='deleted'),
    ],
)
def test_job_status(job, expected):
    assert job_status(job, lambda: 1794391200.0) == expected


def test_pod_gpus_counts_requests_init_peak_and_fraction():
    assert pod_gpus(pod(gpus=2)) == 2
    assert pod_gpus(pod(gpus=0, fraction='0.5')) == 0.5
    p = pod(gpus=1)
    p['spec']['initContainers'] = [{'name': 'init', 'resources': {'limits': {'nvidia.com/gpu': 3}}}]
    assert pod_gpus(p) == 3


def test_normal_workload():
    t, clock = tracker()
    # The first observation is a baseline.
    assert t.update([podgroup()], [pod(phase='Pending', gpus=2)]) == []
    clock.now = 15
    assert totals(t.update([podgroup()], [pod(gpus=2)])) == {'team-a': (30, 0)}
    clock.now = 30
    assert totals(t.update([podgroup()], [pod(gpus=2)])) == {'team-a': (0, 30)}
    # Finishes 5 seconds into the next interval: only those seconds count, and nothing after. Running ends with the
    # pod, not when the Job controller marks the Job complete 7 seconds later.
    clock.now = 45
    done = [pod(phase='Succeeded', gpus=2, finished_at='2026-11-11T10:00:35Z')]
    complete = {'pg-uid': OwnerStatus(finished_at=clock.wall_start + 42)}
    assert totals(t.update([podgroup()], done, complete)) == {'team-a': (0, 10)}
    clock.now = 60
    assert t.update([podgroup()], done, complete) == []


def test_partial_scheduling_counts_the_whole_request_as_badput():
    # KAI allocated the PodGroup (`last-start-timestamp`), but one of its pods is still pending: the scheduler's
    # admission alone does not end the badput.
    t, clock = tracker()
    pg = podgroup(min_member=1, last_start=START)
    partial = [pod(gpus=3), pod(phase='Pending', gpus=3, index=1)]
    t.update([pg], partial)
    clock.now = 15
    assert totals(t.update([pg], partial)) == {'team-a': (90, 0)}
    full = [pod(gpus=3), pod(gpus=3, index=1)]
    clock.now = 30
    assert totals(t.update([pg], full)) == {'team-a': (90, 0)}
    clock.now = 45
    assert totals(t.update([pg], full)) == {'team-a': (0, 90)}


def test_preempted_podgroup_keeps_its_request_until_the_job_gives_up():
    t, clock = tracker()
    t.update([podgroup(last_start=START)], [pod(gpus=2)])
    clock.now = 15
    evicted = podgroup(last_start=START, last_eviction=EVICTED)
    # The evicted pod is gone and the replacement is not created yet; the owning Job is still active.
    assert totals(t.update([evicted], [], {'pg-uid': ACTIVE_JOB})) == {'team-a': (0, 30)}
    clock.now = 30
    # The Job counted the eviction as a failure and created no replacement pod: the request is kept meanwhile.
    [waiting] = t.update([evicted], [], {'pg-uid': ACTIVE_JOB})
    assert (waiting.gpu_seconds, waiting.cause, waiting.reason) == (30, 'preemption_or_reclaim', 'Evicted')
    clock.now = 45
    # The Job failed 5 seconds into the interval: only those seconds count, and nothing after.
    failed = {'pg-uid': OwnerStatus(finished_at=clock.wall_start + 35)}
    assert totals(t.update([evicted], [], failed)) == {'team-a': (10, 0)}
    clock.now = 60
    assert t.update([evicted], [], failed) == []


def test_podgroup_without_pods_and_unknown_owner_is_not_counted():
    # Such as a PodGroup left behind by a PyTorchJob: nothing says it waits for GPUs, so it must not accrue badput.
    t, clock = tracker()
    t.update([podgroup()], [pod(gpus=2)])
    clock.now = 15
    assert totals(t.update([podgroup()], [])) == {'team-a': (0, 30)}
    clock.now = 30
    assert t.update([podgroup()], []) == []


def test_disappeared_podgroup_and_reset():
    t, clock = tracker()
    t.update([podgroup()], [pod(phase='Pending')])
    clock.now = 15
    assert t.update([], []) == []
    t.update([podgroup()], [pod(phase='Pending')])
    t.reset()
    clock.now = 30
    assert t.update([podgroup()], [pod(phase='Pending')]) == []


@pytest.mark.parametrize(
    'phase, badput, fully_admitted, reason_tags',
    [
        pytest.param('Pending', 30, 0, ['reason:startup_or_system', 'scheduler_reason:PodsPending'], id='waiting'),
        pytest.param('Running', 0, 30, [], id='running'),
    ],
)
def test_collector_submits_one_series_per_podgroup_and_metric(
    aggregator, instance, mocker, phase, badput, fully_admitted, reason_tags
):
    client = mocker.MagicMock()
    client.list_podgroups.return_value = [podgroup()]
    client.list_pods.return_value = [pod(phase=phase, gpus=2)]
    client.read_job.side_effect = AssertionError('a PodGroup with pods needs no Job lookup')
    # Instance tags, such as the ones Autodiscovery copies from the scraped pods, are not added to the series.
    _, collector, clock = collector_with(
        {**instance, 'tags': ['kube_namespace:kai-system', 'pod_name:p']}, mocker, client
    )
    collector.collect()
    clock.now = 15
    collector.collect()

    client.list_pods.assert_called_with(field_selector='spec.schedulerName=kai-scheduler')
    tags = [
        'job_scheduler:kai',
        'kube_namespace:ns',
        'kai_queue:team-a',
        'job_scheduler_queue:team-a',
        'kai_pod_group:pg',
        'job_scheduler_workload:pg',
    ]
    aggregator.assert_metric(BADPUT_METRIC, value=badput / 3600, tags=[*tags, *reason_tags], count=1)
    aggregator.assert_metric(FULLY_ADMITTED_METRIC, value=fully_admitted / 3600, tags=tags, count=1)
    # Nothing else: one series per PodGroup and metric.
    assert len(aggregator.metrics(BADPUT_METRIC)) == 1
    assert len(aggregator.metrics(FULLY_ADMITTED_METRIC)) == 1
    # The goodput metrics are shared by the scheduler integrations, so they are documented in the GPU integration.
    gpu_metadata = os.path.join(os.path.dirname(__file__), '..', '..', 'gpu', 'metadata.csv')
    with open(gpu_metadata) as f:
        metadata = {row['metric_name']: row for row in csv.DictReader(f)}
    aggregator.assert_metrics_using_metadata(metadata, check_submission_type=True)


def test_collector_api_failure_resets_the_baseline_and_warns_once_per_streak(instance, mocker, caplog):
    client = mocker.MagicMock()
    client.list_podgroups.return_value = [podgroup()]
    client.list_pods.return_value = [pod(phase='Pending')]
    _, collector, _ = collector_with(instance, mocker, client)
    collector.collect()
    assert collector.tracker.previous
    client.list_pods.side_effect = Exception('boom')
    with caplog.at_level('WARNING'):
        collector.collect()
        collector.collect()
    assert collector.tracker.previous is None
    assert caplog.text.count('Cannot collect KAI scheduling goodput from the Kubernetes API') == 1


def test_collector_reads_the_job_of_a_tracked_podgroup_without_pods(instance, mocker):
    client = mocker.MagicMock()
    client.read_job.return_value = FAILED_JOB
    _, collector, _ = collector_with(instance, mocker, client)
    pytorch = podgroup('pytorch')
    pytorch['metadata']['ownerReferences'] = [{'apiVersion': 'kubeflow.org/v1', 'kind': 'PyTorchJob', 'name': 'p'}]
    pgs = [podgroup(owner_job='train'), podgroup('other', owner_job='other'), pytorch, podgroup('new', owner_job='new')]
    collector.tracker.update(pgs[:3], [pod(), pod('other'), pod('pytorch')])

    owners = collector.owner_statuses(pgs, {('ns', 'other'): [pod('other')]})

    # Only the tracked PodGroup owned by a batch Job and without an active pod is looked up: `other` has a running
    # pod, `pytorch` is not owned by a batch Job, and `new` is untracked.
    client.read_job.assert_called_once_with('ns', 'train')
    assert owners == {'pg-uid': OwnerStatus(finished_at=1794391220.0)}


def test_collector_warns_once_per_streak_of_job_lookup_failures(instance, mocker, caplog):
    client = mocker.MagicMock()
    client.read_job.side_effect = Exception('forbidden')
    _, collector, _ = collector_with(instance, mocker, client)
    pgs = [podgroup(owner_job='train')]
    collector.tracker.update(pgs, [pod()])
    with caplog.at_level('WARNING'):
        # A failed lookup leaves the owner unknown, so the PodGroup without pods stops counting.
        assert collector.owner_statuses(pgs, {}) == {}
        collector.owner_statuses(pgs, {})
    assert caplog.text.count('cannot read the owning Job of 1 KAI PodGroups') == 1
    client.read_job.side_effect = None
    client.read_job.return_value = {'status': {'active': 1}}
    assert collector.owner_statuses(pgs, {}) == {'pg-uid': ACTIVE_JOB}
    assert not collector.job_lookups_failing


def test_badput_tags_the_category_and_the_raw_reason():
    # Without a KAI reason, partial scheduling and scheduled pods that do not run are both `startup_or_system`;
    # `scheduler_reason` tells which one it is.
    t, clock = tracker()
    pgs = [podgroup('quota', unschedulable='OverLimit'), podgroup('partial'), podgroup('pending'), podgroup('running')]
    pods = [
        pod('quota', phase='Pending', gpus=2),
        pod('partial', gpus=2),
        pod('partial', phase='Pending', gpus=2, index=1),
        pod('pending', phase='Pending', gpus=2),
        pod('running', gpus=8),
    ]
    t.update(pgs, pods)
    clock.now = 10
    contributions = t.update(pgs, pods)

    reasons = {}
    for tags in badput_tags(contributions):
        assert sum(tag.startswith('reason:') for tag in tags) == 1
        assert sum(tag.startswith('scheduler_reason:') for tag in tags) == 1
        values = dict(tag.split(':', 1) for tag in tags)
        reasons[values['kai_pod_group']] = (values['reason'], values['scheduler_reason'])
    assert reasons == {
        'quota': ('quota_or_capacity', 'OverLimit'),
        'partial': ('startup_or_system', 'PartiallyRunning'),
        'pending': ('startup_or_system', 'PodsPending'),
    }
    # The running PodGroup stays fully admitted next to the waiting ones.
    assert totals(contributions) == {'team-a': (80, 80)}
    assert badput_by_reason(contributions) == {
        QueueKey('ns', 'team-a'): {
            ('quota_or_capacity', 'OverLimit'): 20,
            ('startup_or_system', 'PartiallyRunning'): 40,
            ('startup_or_system', 'PodsPending'): 20,
        }
    }


@pytest.mark.parametrize(
    'state, reason, expected',
    [
        pytest.param(SchedulingState.WAITING, 'OverLimit', 'quota_or_capacity', id='over_limit'),
        pytest.param(SchedulingState.WAITING, 'NonPreemptibleOverQuota', 'quota_or_capacity', id='over_quota'),
        pytest.param(SchedulingState.WAITING, 'PodSchedulingErrors', 'other_or_unknown', id='no_room'),
        pytest.param(SchedulingState.WAITING, 'PreemptionDelayNotElapsed', 'preemption_or_reclaim', id='delay'),
        pytest.param(SchedulingState.WAITING, 'QueueDoesNotExist', 'configuration_or_request', id='no_queue'),
        pytest.param(SchedulingState.WAITING, 'PodsPending', 'startup_or_system', id='pods_pending'),
        pytest.param(SchedulingState.WAITING, 'PartiallyRunning', 'startup_or_system', id='partially_running'),
        pytest.param(SchedulingState.WAITING, 'NoPods', 'startup_or_system', id='no_pods'),
        pytest.param(SchedulingState.WAITING, 'SomethingNew', 'other_or_unknown', id='other_or_unknown'),
        pytest.param(SchedulingState.PREEMPTED, 'Evicted', 'preemption_or_reclaim', id='preempted'),
        pytest.param(SchedulingState.RUNNABLE, None, None, id='not_badput'),
    ],
)
def test_normalize_reason(state, reason, expected):
    assert normalize_reason(state, reason) == expected


def test_check_runs_goodput_when_the_scrape_fails(dd_run_check, instance, mock_http_response, mocker):
    collect = mocker.patch.object(GoodputCollector, 'collect')
    check = KaiSchedulerCheck('kai_scheduler', {}, [{**instance, 'collect_scheduling_goodput': True}])
    mock_http_response(status_code=500)
    with pytest.raises(Exception):
        dd_run_check(check)
    assert isinstance(check.goodput, GoodputCollector)
    collect.assert_called_once()


def test_check_goodput_failure_resets_and_logs_one_traceback(
    dd_run_check, instance, mock_http_response, mocker, caplog
):
    mocker.patch.object(GoodputCollector, 'collect', side_effect=RuntimeError('bug'))
    reset = mocker.patch('datadog_checks.kai_scheduler.goodput.GoodputTracker.reset')
    check = KaiSchedulerCheck(
        'kai_scheduler', {}, [{**instance, 'collect_scheduling_goodput': True, 'collect_podgroup_events': False}]
    )
    mock_http_response(file_path=get_fixture_path('scheduler.txt'))
    with caplog.at_level('WARNING'):
        dd_run_check(check)
        dd_run_check(check)
    records = [r for r in caplog.records if 'Cannot collect KAI scheduling goodput' in r.getMessage()]
    assert len(records) == 2
    assert records[0].exc_info and not records[1].exc_info
    assert reset.call_count == 2


def test_per_podgroup_series_sum_to_the_right_totals_for_any_grouping():
    """18 PodGroups in 3 queues, some at the same time and some at different times, each waiting then running.

    Summing the per-PodGroup points by queue, by reason, by PodGroup, or all of them, must give the GPU-hours computed
    from each PodGroup's own timeline, as a query that sums the series by any tag would.
    """
    queues = ['team-a', 'team-b', 'team-c']
    # Waiting for quota, as KAI reports it, or bound with its pods not running yet: two different reasons.
    waiting_reasons = {'OverLimit': 'quota_or_capacity', None: 'startup_or_system'}
    # name -> (queue, GPUs, KAI reason, created poll, running poll, finished poll), in 10-second polls.
    timelines = {
        f'pg{i}': (queues[i % 3], 1 + i % 4, list(waiting_reasons)[i % 2], i % 5, i % 5 + 1 + i % 3, i % 5 + 3 + i % 4)
        for i in range(18)
    }
    t, clock = tracker()
    sums = defaultdict(float)
    for poll in range(12):
        clock.now = poll * 10
        pgs, pods = [], []
        for name, (queue, gpus, reason, created, running, finished) in timelines.items():
            if poll < created:
                continue
            waiting = created <= poll < running
            pgs.append(podgroup(name, queue=queue, unschedulable=reason if waiting else None))
            if poll >= finished:
                done_at = datetime.fromtimestamp(clock.wall_start + finished * 10, timezone.utc)
                pods.append(pod(name, phase='Succeeded', gpus=gpus, finished_at=done_at.strftime('%Y-%m-%dT%H:%M:%SZ')))
            elif poll >= running:
                pods.append(pod(name, gpus=gpus))
            else:
                pods.append(pod(name, phase='Pending', gpus=gpus))
        for metric, value, tags in workload_points(t.update(pgs, pods)):
            assert sum(tag.startswith('kai_pod_group:') for tag in tags) == 1
            tag = dict(tag.split(':', 1) for tag in tags)
            sums[(metric, 'queue', tag['kai_queue'])] += value
            assert tag['job_scheduler_workload'] == tag['kai_pod_group']
            sums[(metric, 'workload', tag['kai_pod_group'])] += value
            sums[(metric, 'total', None)] += value
            if 'reason' in tag:
                sums[(metric, 'reason', tag['reason'])] += value

    expected = defaultdict(float)
    for name, (queue, gpus, reason, created, running, finished) in timelines.items():
        badput = gpus * (running - created) * 10 / 3600
        fully_admitted = gpus * (finished - running) * 10 / 3600
        for key in (('queue', queue), ('workload', name), ('total', None)):
            expected[(BADPUT_METRIC, *key)] += badput
            expected[(FULLY_ADMITTED_METRIC, *key)] += fully_admitted
        expected[(BADPUT_METRIC, 'reason', waiting_reasons[reason])] += badput
    assert sums.keys() == expected.keys()
    for key in expected:
        assert sums[key] == pytest.approx(expected[key]), key


def test_collector_rereads_active_jobs_only_after_the_ttl(instance, mocker):
    from datadog_checks.kai_scheduler.goodput import OWNER_STATUS_TTL

    client = mocker.MagicMock()
    client.read_job.return_value = {'status': {'active': 1}}
    _, collector, clock = collector_with(instance, mocker, client)
    pgs = [podgroup(owner_job='train')]
    # The PodGroup already waits for a retry: its Job status is reused.
    collector.tracker.update(pgs, [pod(phase='Pending')])
    collector.owner_statuses(pgs, {})
    clock.now = OWNER_STATUS_TTL - 1
    collector.owner_statuses(pgs, {})
    assert client.read_job.call_count == 1
    clock.now = OWNER_STATUS_TTL + 1
    collector.owner_statuses(pgs, {})
    assert client.read_job.call_count == 2


@pytest.mark.parametrize(
    'status, expected', [pytest.param(404, None, id='deleted'), pytest.param(403, 'raise', id='forbidden')]
)
def test_read_job_returns_none_only_for_a_deleted_job(mocker, status, expected):
    from kubernetes.client import ApiException

    from datadog_checks.kai_scheduler.kube_client import KubernetesAPIClient

    mocker.patch('datadog_checks.kai_scheduler.kube_client.config.load_incluster_config')
    client = KubernetesAPIClient()
    mocker.patch.object(client.batch, 'read_namespaced_job', side_effect=ApiException(status=status))
    if expected == 'raise':
        with pytest.raises(ApiException):
            client.read_job('ns', 'train')
    else:
        assert client.read_job('ns', 'train') is None


def test_job_failure_time_closes_the_last_retry_wait():
    # The pod failed and the Job waited to retry it, then failed: the wait lasts until the Job failure. The pods of the
    # failed attempts do not inflate the request: the PodGroup still needs 2 GPUs, not 6.
    t, clock = tracker()
    t.update([podgroup()], [pod(gpus=2)])
    clock.now = 15
    failed_pods = [pod(phase='Failed', gpus=2, finished_at='2026-11-11T10:00:10Z', index=i) for i in range(3)]
    # Running ended when the pods failed, 10 seconds into the interval.
    assert totals(t.update([podgroup()], failed_pods, {'pg-uid': ACTIVE_JOB})) == {'team-a': (0, 20)}
    clock.now = 30
    failed_job = {'pg-uid': OwnerStatus(finished_at=clock.wall_start + 25)}
    assert totals(t.update([podgroup()], failed_pods, failed_job)) == {'team-a': (20, 0)}


def test_failed_pod_of_an_earlier_attempt_does_not_end_the_running_retry():
    # The first attempt failed at +5s and its retry was running at +15s; by +30s the retry pod was deleted, leaving
    # only the old failed pod while the Job is still active.
    old_failure = pod(phase='Failed', gpus=2, finished_at='2026-11-11T10:00:05Z')
    t, clock = tracker()
    t.update([podgroup()], [pod(gpus=2, index=1)], {'pg-uid': ACTIVE_JOB})
    clock.now = 15
    t.update([podgroup()], [old_failure, pod(gpus=2, index=1)], {'pg-uid': ACTIVE_JOB})
    clock.now = 30
    # The retry termination time is unknown, so the interval it was observed running counts in full.
    assert totals(t.update([podgroup()], [old_failure], {'pg-uid': ACTIVE_JOB})) == {'team-a': (0, 30)}


def test_cpu_pods_count_no_gpu_time():
    t, clock = tracker()
    pgs = [podgroup(), podgroup('cpu')]
    t.update(pgs, [pod(gpus=2), pod(gpus=0, index=1), pod('cpu', gpus=0)])
    clock.now = 15
    tail = [pod(phase='Succeeded', gpus=2), pod(gpus=0, index=1), pod('cpu', gpus=0)]
    # The last GPU interval still counts the GPUs of the previous poll; a PodGroup that never requested a GPU is not
    # counted at all.
    contributions = t.update(pgs, tail)
    assert [c.name for c in contributions] == ['ns/pg']
    assert totals(contributions) == {'team-a': (0, 30)}
    clock.now = 30
    assert t.update(pgs, tail) == []


def test_collector_rereads_the_job_after_a_retry_ran(instance, mocker):
    # The Job was active while its first attempt waited to be retried; the retry then ran and failed, and so did the
    # Job: the status read before the retry must not be reused.
    client = mocker.MagicMock()
    client.read_job.return_value = {'status': {'active': 1}}
    _, collector, clock = collector_with(instance, mocker, client)
    pgs = [podgroup(owner_job='train')]
    collector.tracker.update(pgs, [pod()])
    collector.owner_statuses(pgs, {})
    clock.now = 10
    collector.owner_statuses(pgs, {('ns', 'pg'): [pod()]})
    clock.now = 20
    collector.owner_statuses(pgs, {})
    assert client.read_job.call_count == 2


def test_failed_init_container_closes_the_last_interval():
    t, clock = tracker()
    t.update([podgroup()], [pod(phase='Pending', gpus=2)])
    clock.now = 15
    failed = pod(phase='Failed', gpus=2)
    failed['status']['initContainerStatuses'] = [{'state': {'terminated': {'finishedAt': '2026-11-11T10:00:05Z'}}}]
    assert totals(t.update([podgroup()], [failed])) == {'team-a': (10, 0)}


def test_job_read_right_after_the_pods_stop_is_read_again(aggregator, instance, mocker):
    # The pod completed 5 seconds into the interval, but the Job controller marked the Job complete only at +16, after
    # the next poll had read it as active.
    client = mocker.MagicMock()
    client.list_podgroups.return_value = [podgroup(owner_job='train')]
    client.list_pods.return_value = [pod(gpus=2)]
    complete = {
        'status': {'conditions': [{'type': 'Complete', 'status': 'True', 'lastTransitionTime': '2026-11-11T10:00:16Z'}]}
    }
    client.read_job.side_effect = [{'status': {'active': 1}}, complete]
    _, collector, clock = collector_with(instance, mocker, client)
    collector.collect()
    client.list_pods.return_value = [pod(phase='Succeeded', gpus=2, finished_at='2026-11-11T10:00:05Z')]
    for now in (15, 30, 45):
        clock.now = now
        collector.collect()

    assert client.read_job.call_count == 2
    # Running ended with the pod, and the wait for the Job to complete lasted 1 second after the poll at 15.
    assert sum(m.value for m in aggregator.metrics(FULLY_ADMITTED_METRIC)) == pytest.approx(2 * 5 / 3600)
    assert sum(m.value for m in aggregator.metrics(BADPUT_METRIC)) == pytest.approx(2 * 1 / 3600)


@pytest.mark.parametrize(
    ('label', 'expected'),
    [
        ('NVIDIA-A100-SXM4-80GB', 'a100'),
        ('NVIDIA-H100-80GB-HBM3', 'h100'),
        ('NVIDIA-GeForce-RTX-4090', 'rtx_4090'),
        ('AMD-Instinct-MI300X', 'mi300x'),
        ('something-else', None),
        (None, None),
    ],
)
def test_extract_gpu_type(label, expected):
    assert extract_gpu_type(label) == expected


def affinity_pod(*terms):
    result = pod()
    result['spec']['affinity'] = {
        'nodeAffinity': {
            'requiredDuringSchedulingIgnoredDuringExecution': {
                'nodeSelectorTerms': [
                    {'matchExpressions': [{'key': 'nvidia.com/gpu.product', 'operator': 'In', 'values': values}]}
                    for values in terms
                ]
            }
        }
    }
    return result


def selector_pod(model, **kwargs):
    result = pod(**kwargs)
    result['spec']['nodeSelector'] = {'nvidia.com/gpu.product': model}
    return result


@pytest.mark.parametrize(
    ('pod_with_constraint', 'expected'),
    [
        pytest.param(pod(), None, id='unconstrained'),
        pytest.param(selector_pod('NVIDIA-A100-SXM4-80GB'), 'a100', id='selector'),
        pytest.param(affinity_pod(['NVIDIA-H100-80GB-HBM3']), 'h100', id='affinity'),
        pytest.param(affinity_pod(['NVIDIA-A100-SXM4-80GB', 'NVIDIA-H100-80GB-HBM3']), None, id='several_models'),
        pytest.param(affinity_pod(['NVIDIA-A100-SXM4-80GB'], ['NVIDIA-H100-80GB-HBM3']), None, id='different_terms'),
    ],
)
def test_pod_gpu_type(pod_with_constraint, expected):
    assert pod_gpu_type(pod_with_constraint) == expected


def test_gpu_type_follows_the_model_the_active_pods_require():
    t, clock = tracker()
    a100 = selector_pod('NVIDIA-A100-SXM4-80GB', phase='Pending', gpus=2)
    h100 = selector_pod('NVIDIA-H100-80GB-HBM3', phase='Pending', gpus=2, index=1)
    t.update([podgroup()], [a100])
    clock.now = 10
    points = workload_points(t.update([podgroup()], [a100]))
    assert len(points) == 2
    assert all('gpu_type:a100' in tags for _, _, tags in points)

    # The pods go missing for a moment while the Job is active: the series keep the model.
    clock.now = 20
    t.update([podgroup()], [], {'pg-uid': ACTIVE_JOB})
    clock.now = 30
    [missing] = t.update([podgroup()], [a100, h100])
    assert missing.gpu_type == 'a100'

    # GPU-hours of pods requiring different models must not be reported under the model seen first.
    clock.now = 40
    [mixed] = t.update([podgroup()], [a100, h100])
    assert mixed.gpu_type is None
