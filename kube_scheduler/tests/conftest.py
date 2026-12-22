# (C) Datadog, Inc. 2022-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from copy import deepcopy

import pytest

from datadog_checks.base.checks.kube_leader import ElectionRecordAnnotation
from datadog_checks.kube_scheduler import KubeSchedulerCheck

INSTANCE = {
    'prometheus_url': 'http://localhost:10251/metrics',
    'send_histograms_buckets': True,
}


@pytest.fixture(scope='session')
def dd_environment():
    yield deepcopy(INSTANCE)


@pytest.fixture
def instance():
    return deepcopy(INSTANCE)


@pytest.fixture
def mock_leader(mocker):
    record = mocker.Mock(
        spec=ElectionRecordAnnotation,
        kind='endpoints',
        transitions=3,
        lease_duration=15,
        seconds_until_renew=-16,
        summary='',
    )
    record.validate.return_value = (True, None)
    mocker.patch.object(KubeSchedulerCheck, '_get_record', return_value=record)
