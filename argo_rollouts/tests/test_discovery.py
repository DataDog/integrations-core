# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest

from datadog_checks.argo_rollouts.config_models import discovery
from datadog_checks.base.utils.discovery import Port, Service
from datadog_checks.base.utils.http import RequestsWrapper


@pytest.fixture(autouse=True)
def reset_caplog(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    caplog.set_level(logging.WARNING, logger='datadog_checks.test')
    yield


def test_discovery_candidate_does_not_emit_kerberos_auth_disabled(caplog: pytest.LogCaptureFixture):
    service = Service(
        id='containerd://abc',
        host='10.0.0.5',
        ports=(Port(number=8090, name='metrics'),),
    )

    candidate = next(iter(discovery.candidates(service)))
    instance = candidate['instances'][0]

    assert 'kerberos_auth' not in instance

    RequestsWrapper(
        instance,
        candidate['init_config'],
        logger=logging.getLogger('datadog_checks.test'),
    )

    assert not [record for record in caplog.records if 'Kerberos auth' in record.message]
    assert instance['openmetrics_endpoint'] == 'http://10.0.0.5:8090/metrics'
