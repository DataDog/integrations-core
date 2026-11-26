# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Synthetic scheduling scenarios for the scheduling goodput.

Each scenario is a sequence of Workload List snapshots taken at known times, with the GPU-seconds every Workload is
expected to contribute at each poll, which `test_goodput.py` asserts.
"""

from __future__ import annotations

from collections import defaultdict
from typing import NamedTuple

from datadog_checks.kueue.goodput import Category, GoodputTracker, QueueKey, aggregate

WALL_START = 1_781_604_000.0  # 2026-06-16T10:00:00Z


def iso(t: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(WALL_START + t, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def condition(type_, status, reason, t=0):
    return {'type': type_, 'status': status, 'reason': reason, 'lastTransitionTime': iso(t), 'message': ''}


# Condition sets for the Kueue states used in the scenarios, as Kueue reports them with `waitForPodsReady`, which
# sets `PodsReady` on every Workload, pending ones included. The `_no_podsready` ones are as Kueue reports them
# without it.
STATES = {
    'pending_quota': [
        condition('QuotaReserved', 'False', 'WaitingForQuota'),
        condition('PodsReady', 'False', 'WaitForStart'),
    ],
    'pending_max_quota': [
        condition('QuotaReserved', 'False', 'ExceedsMaxQuota'),
        condition('PodsReady', 'False', 'WaitForStart'),
    ],
    'pending_no_podsready': [condition('QuotaReserved', 'False', 'Pending')],
    'quota_reserved': [
        condition('QuotaReserved', 'True', 'QuotaReserved'),
        condition('Admitted', 'False', 'UnsatisfiedAdmissionChecks'),
        condition('PodsReady', 'False', 'WaitForStart'),
    ],
    'admitted_pods_pending': [
        condition('QuotaReserved', 'True', 'QuotaReserved'),
        condition('Admitted', 'True', 'Admitted'),
        condition('PodsReady', 'False', 'WaitForStart'),
    ],
    'admitted_no_podsready': [
        condition('QuotaReserved', 'True', 'QuotaReserved'),
        condition('Admitted', 'True', 'Admitted'),
    ],
    'running': [
        condition('QuotaReserved', 'True', 'QuotaReserved'),
        condition('Admitted', 'True', 'Admitted'),
        condition('PodsReady', 'True', 'Started'),
    ],
    # Kueue reports it when a ready pod stops being ready, and for a few seconds while completing pods terminate.
    'recovering': [
        condition('QuotaReserved', 'True', 'QuotaReserved'),
        condition('Admitted', 'True', 'Admitted'),
        condition('PodsReady', 'False', 'WaitForRecovery'),
    ],
    'preempted': [
        condition('QuotaReserved', 'False', 'Pending'),
        condition('Admitted', 'False', 'NoReservation'),
        condition('PodsReady', 'False', 'WaitForStart'),
        condition('Evicted', 'True', 'Preempted'),
        condition('Preempted', 'True', 'InClusterQueue'),
    ],
}


def workload(
    name,
    state,
    gpus_per_pod,
    pods=1,
    namespace='team-a',
    local_queue='gpu',
    cluster_queue='a100-cq',
    finished_at=None,
    active=True,
):
    """Build a Kueue Workload. The ClusterQueue is only in the admission once quota is reserved, as in Kueue."""
    # `finished` is `running` plus a `Finished` condition; any other unknown state is a typo in the test.
    conditions = [dict(c) for c in STATES['running' if state == 'finished' else state]]
    if state == 'finished':
        conditions.append(condition('Finished', 'True', 'Succeeded', finished_at))
    status = {'conditions': conditions}
    if state in (
        'quota_reserved',
        'admitted_pods_pending',
        'admitted_no_podsready',
        'running',
        'recovering',
        'finished',
    ):
        status['admission'] = {'clusterQueue': cluster_queue}
    spec = {
        'queueName': local_queue,
        'podSets': [
            {
                'name': 'main',
                'count': pods,
                'template': {
                    'spec': {
                        'containers': [{'name': 'trainer', 'resources': {'limits': {'nvidia.com/gpu': gpus_per_pod}}}]
                    }
                },
            }
        ],
    }
    if not active:
        spec['active'] = False
    return {
        'metadata': {'name': name, 'namespace': namespace, 'uid': f'{namespace}-{name}-uid'},
        'spec': spec,
        'status': status,
    }


class Poll(NamedTuple):
    t: float
    workloads: list[dict]
    # Expected (badput, fully_admitted) GPU-seconds per Workload name for the interval ending at this poll.
    expected: dict[str, tuple[float, float]]


class Scenario(NamedTuple):
    name: str
    polls: list[Poll]
    # Expected (badput, fully_admitted) GPU-seconds per (namespace, local_queue, cluster_queue) over the whole run.
    expected_queues: dict[QueueKey, tuple[float, float]]


class Clock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def wall(self):
        return WALL_START + self.t


def cluster_queue_from_tagger(namespace, local_queue):
    """What the Agent tagger returns for the LocalQueues of the scenarios."""
    return {('team-a', 'gpu'): 'a100-cq', ('team-b', 'research'): 'h100-cq'}.get((namespace, local_queue))


def run(scenario: Scenario) -> tuple[list[tuple[float, dict, dict]], dict[QueueKey, tuple[float, float]]]:
    """Return the `(time, expected, actual)` GPU-seconds per Workload of every poll, and the totals per queue."""
    clock = Clock()
    tracker = GoodputTracker(monotonic=clock.monotonic, wall=clock.wall)
    polls = []
    totals: dict[QueueKey, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for poll in scenario.polls:
        clock.t = poll.t
        contributions = tracker.update(poll.workloads, cluster_queue_from_tagger)
        for queue, queue_totals in aggregate(contributions).items():
            totals[queue][0] += queue_totals.badput
            totals[queue][1] += queue_totals.fully_admitted
        actual = {
            c.name.split('/', 1)[1]: (
                c.gpu_seconds if c.category == Category.BADPUT else 0.0,
                c.gpu_seconds if c.category == Category.FULLY_ADMITTED else 0.0,
            )
            for c in contributions
        }
        polls.append((poll.t, poll.expected, actual))
    return polls, {queue: tuple(values) for queue, values in totals.items()}


A100 = QueueKey('team-a', 'gpu', 'a100-cq')
H100 = QueueKey('team-b', 'research', 'h100-cq')

SCENARIOS = [
    # A satisfiable 4-GPU Workload waits, is admitted, becomes ready, runs and finishes at t=45.
    Scenario(
        'normal',
        [
            Poll(0, [workload('train', 'pending_quota', 4)], {}),
            Poll(10, [workload('train', 'pending_quota', 4)], {'train': (40, 0)}),
            Poll(20, [workload('train', 'admitted_pods_pending', 4)], {'train': (40, 0)}),
            Poll(30, [workload('train', 'running', 4)], {'train': (40, 0)}),
            Poll(40, [workload('train', 'running', 4)], {'train': (0, 40)}),
            Poll(50, [workload('train', 'finished', 4, finished_at=45)], {'train': (0, 20)}),
            Poll(60, [workload('train', 'finished', 4, finished_at=45)], {}),
        ],
        {A100: (120, 60)},
    ),
    # A 16-GPU Workload exceeds the maximum quota and never starts.
    Scenario(
        'insufficient_resources',
        [
            Poll(t, [workload('huge', 'pending_max_quota', 8, pods=2)], {} if t == 0 else {'huge': (160, 0)})
            for t in (0, 10, 20, 30)
        ],
        {A100: (480, 0)},
    ),
    # An admitted 2x4-GPU Workload with one pod running: Kueue keeps PodsReady=False until both are ready.
    Scenario(
        'partial_scheduling',
        [
            Poll(0, [workload('dist', 'admitted_pods_pending', 4, pods=2)], {}),
            Poll(10, [workload('dist', 'admitted_pods_pending', 4, pods=2)], {'dist': (80, 0)}),
            Poll(20, [workload('dist', 'running', 4, pods=2)], {'dist': (80, 0)}),
            Poll(30, [workload('dist', 'running', 4, pods=2)], {'dist': (0, 80)}),
        ],
        {A100: (160, 80)},
    ),
    # Quota reserved, then admitted, with pods pending for two polls before running.
    Scenario(
        'admitted_unable_to_run',
        [
            Poll(0, [workload('job', 'quota_reserved', 2)], {}),
            Poll(10, [workload('job', 'admitted_pods_pending', 2)], {'job': (20, 0)}),
            Poll(20, [workload('job', 'admitted_pods_pending', 2)], {'job': (20, 0)}),
            Poll(30, [workload('job', 'running', 2)], {'job': (20, 0)}),
            Poll(40, [workload('job', 'running', 2)], {'job': (0, 20)}),
        ],
        {A100: (60, 20)},
    ),
    # An 8-GPU Workload runs while 4-GPU Workloads wait for A100 quota; a second one arrives at t=10.
    Scenario(
        'kueue_quota_exhausted',
        [
            Poll(0, [workload('running', 'running', 8), workload('wait-1', 'pending_quota', 4)], {}),
            Poll(
                10,
                [
                    workload('running', 'running', 8),
                    workload('wait-1', 'pending_quota', 4),
                    workload('wait-2', 'pending_quota', 4),
                ],
                {'running': (0, 80), 'wait-1': (40, 0)},
            ),
            Poll(
                20,
                [
                    workload('running', 'running', 8),
                    workload('wait-1', 'pending_quota', 4),
                    workload('wait-2', 'pending_quota', 4),
                ],
                {'running': (0, 80), 'wait-1': (40, 0), 'wait-2': (40, 0)},
            ),
        ],
        {A100: (120, 160)},
    ),
    # Six Workloads in different states in one queue, over one 10s interval.
    Scenario(
        'multiple_workloads_one_queue',
        [
            Poll(
                0,
                [
                    workload('w1-running', 'running', 8),
                    workload('w2-pending', 'pending_quota', 2),
                    workload('w3-not-ready', 'admitted_pods_pending', 2, pods=2),
                    workload('w4-no-podsready', 'admitted_no_podsready', 2),
                    workload('w5-finishing', 'running', 4),
                    workload('w6-inactive', 'pending_quota', 4, active=False),
                ],
                {},
            ),
            Poll(
                10,
                [
                    workload('w1-running', 'running', 8),
                    workload('w2-pending', 'pending_quota', 2),
                    workload('w3-not-ready', 'admitted_pods_pending', 2, pods=2),
                    workload('w4-no-podsready', 'admitted_no_podsready', 2),
                    workload('w5-finishing', 'finished', 4, finished_at=5),
                    workload('w6-inactive', 'pending_quota', 4, active=False),
                ],
                {'w1-running': (0, 80), 'w2-pending': (20, 0), 'w3-not-ready': (40, 0), 'w5-finishing': (0, 20)},
            ),
        ],
        {A100: (60, 100)},
    ),
    # team-a/gpu runs one Workload and waits on another; team-b/research only waits.
    Scenario(
        'multiple_queues',
        [
            Poll(
                0,
                [
                    workload('a-run', 'running', 4),
                    workload('a-wait', 'pending_quota', 4),
                    workload('b-wait', 'pending_quota', 8, namespace='team-b', local_queue='research'),
                ],
                {},
            ),
            Poll(
                10,
                [
                    workload('a-run', 'running', 4),
                    workload('a-wait', 'pending_quota', 4),
                    workload('b-wait', 'pending_quota', 8, namespace='team-b', local_queue='research'),
                ],
                {'a-run': (0, 40), 'a-wait': (40, 0), 'b-wait': (80, 0)},
            ),
        ],
        {A100: (40, 40), H100: (80, 0)},
    ),
]
