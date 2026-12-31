# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import errno
import socket
from contextlib import closing

import pytest
import requests
from pytest_mock import MockerFixture

from datadog_checks.base import AgentCheck
from datadog_checks.base.agent import datadog_agent
from datadog_checks.base.errors import ConfigurationError
from datadog_checks.base.utils.http_exceptions import HTTPClientConnectionError, HTTPClientReadTimeoutError

from . import test_backend_contract

endpoint = test_backend_contract.endpoint

pytestmark = pytest.mark.unit


class NeutralCheck(AgentCheck):
    AGNOSTIC_HTTP_CLIENT = True
    __module__ = 'datadog_checks.synthetic_http.check'


@pytest.fixture
def sink(mocker: MockerFixture):
    return mocker.patch.object(datadog_agent, 'emit_http_telemetry', create=True)


@pytest.mark.parametrize(
    ('check_class', 'backend'), [(AgentCheck, 'requests'), (NeutralCheck, 'requests'), (NeutralCheck, 'httpx2')]
)
def test_enabled_control_and_native_use_same_attempt_rules(check_class, backend: str, endpoint: str, sink):
    check = check_class(
        'synthetic_http',
        {'http_telemetry': True},
        [
            {
                'skip_proxy': True,
                'http_backend': backend,
                'auth_type': 'digest',
                'username': 'fixture',
                'password': 'synthetic-secret',
            }
        ],
    )
    with closing(check.http) as client:
        assert client.get(f'{endpoint}/redirect').status_code == 200
        assert client.get(f'{endpoint}/missing').status_code == 404
        assert client.get(f'{endpoint}/digest').status_code == 200

    integration = 'other' if check_class is AgentCheck else 'synthetic_http'
    selection = [('opt_ins', integration, '', 'accepted')] if backend == 'httpx2' else []
    assert [call.args for call in sink.call_args_list] == selection + [
        ('attempts', integration, backend, '2xx'),
        ('requests', integration, backend, '2xx'),
        ('attempts', integration, backend, '4xx'),
        ('requests', integration, backend, '4xx'),
        ('attempts', integration, backend, '2xx'),
        ('requests', integration, backend, '2xx'),
    ]


@pytest.mark.parametrize('enabled', [None, False, True])
def test_fallback_does_not_enable_collection_and_counts_both_paths_when_enabled(
    enabled: bool | None, endpoint: str, sink, mocker: MockerFixture
):
    config = {'skip_proxy': True, 'allow_redirects': False, 'http_backend': 'httpx2'}
    if enabled is not None:
        config['http_telemetry'] = enabled
    mocker.patch.object(socket, 'create_connection', side_effect=ConnectionRefusedError(errno.ECONNREFUSED, 'fixture'))
    check = NeutralCheck('synthetic_http', {}, [config])
    with closing(check.http) as client:
        assert client.get(endpoint).status_code == 200

    assert [call.args for call in sink.call_args_list] == (
        [
            ('opt_ins', 'synthetic_http', '', 'accepted'),
            ('attempts', 'synthetic_http', 'httpx2', 'connection_error'),
            ('attempts', 'synthetic_http', 'requests_fallback', '2xx'),
            ('requests', 'synthetic_http', 'requests_fallback', '2xx'),
        ]
        if enabled
        else []
    )


def test_fallback_failure_records_one_logical_failure(sink, mocker: MockerFixture):
    mocker.patch.object(socket, 'create_connection', side_effect=ConnectionRefusedError(errno.ECONNREFUSED, 'fixture'))
    mocker.patch.object(requests.adapters.HTTPAdapter, 'send', side_effect=requests.ConnectTimeout('fixture'))
    check = NeutralCheck(
        'synthetic_http',
        {},
        [{'skip_proxy': True, 'allow_redirects': False, 'http_backend': 'httpx2', 'http_telemetry': True}],
    )
    with closing(check.http) as client, pytest.raises(requests.ConnectTimeout):
        client.get('http://127.0.0.1:1')

    assert [call.args for call in sink.call_args_list] == [
        ('opt_ins', 'synthetic_http', '', 'accepted'),
        ('attempts', 'synthetic_http', 'httpx2', 'connection_error'),
        ('attempts', 'synthetic_http', 'requests_fallback', 'timeout'),
        ('requests', 'synthetic_http', 'requests_fallback', 'timeout'),
    ]


def test_rejected_opt_in_has_no_attempts_and_unknown_name_is_bucketed(sink):
    check = NeutralCheck(
        'customer-instance-identifier',
        {},
        [{'http_backend': 'httpx2', 'tls_use_host_header': True, 'http_telemetry': True}],
    )
    with pytest.raises(ConfigurationError, match='tls_use_host_header'):
        _ = check.http
    sink.assert_called_once_with('opt_ins', 'other', '', 'rejected')


@pytest.mark.parametrize('backend', ['requests', 'httpx2'])
@pytest.mark.parametrize('consumption', ['complete', 'close', 'failure'])
def test_body_outcome_finishes_telemetry_once(backend: str, consumption: str, endpoint: str, sink):
    check = NeutralCheck('synthetic_http', {}, [{'http_backend': backend, 'skip_proxy': True, 'http_telemetry': True}])
    timeout = (0.5, 0.1)
    with closing(check.http) as client:
        sink.reset_mock()
        url = f'{endpoint}/stall' if consumption == 'failure' else f'{endpoint}/stream'
        with client.get(url, stream=True, timeout=timeout) as response:
            sink.assert_not_called()
            if consumption == 'complete':
                assert response.content == b'caf\xc3\xa9\nsecond\nlast'
            elif consumption == 'failure':
                with pytest.raises(HTTPClientReadTimeoutError):
                    list(response.iter_content())
    outcome = '2xx' if consumption == 'complete' else 'abandoned' if consumption == 'close' else 'body_error'
    assert [call.args for call in sink.call_args_list] == [
        ('attempts', 'synthetic_http', backend, outcome),
        ('requests', 'synthetic_http', backend, outcome),
    ]


@pytest.mark.parametrize(
    ('check_class', 'backend', 'header_error', 'body_error'),
    [
        (AgentCheck, 'requests', requests.ReadTimeout, requests.ConnectionError),
        (NeutralCheck, 'requests', HTTPClientReadTimeoutError, HTTPClientReadTimeoutError),
        (NeutralCheck, 'httpx2', HTTPClientReadTimeoutError, HTTPClientReadTimeoutError),
    ],
)
def test_buffered_timeouts_distinguish_headers_from_body_and_keep_exception_types(
    check_class: type[AgentCheck],
    backend: str,
    header_error: type[Exception],
    body_error: type[Exception],
    endpoint: str,
    sink,
):
    integration = 'other' if check_class is AgentCheck else 'synthetic_http'
    check = check_class('synthetic_http', {}, [{'skip_proxy': True, 'http_backend': backend, 'http_telemetry': True}])
    with closing(check.http) as client:
        sink.reset_mock()
        with pytest.raises(header_error):
            client.get(f'{endpoint}/stall-headers', timeout=(0.5, 0.1))
        with pytest.raises(body_error):
            client.get(f'{endpoint}/stall', timeout=(0.5, 0.1))
    assert [call.args for call in sink.call_args_list] == [
        ('attempts', integration, backend, 'timeout'),
        ('requests', integration, backend, 'timeout'),
        ('attempts', integration, backend, 'body_error'),
        ('requests', integration, backend, 'body_error'),
    ]


def test_instance_can_disable_inherited_telemetry(sink, endpoint: str):
    check = NeutralCheck('synthetic_http', {'http_telemetry': True}, [{'skip_proxy': True, 'http_telemetry': False}])
    with closing(check.http) as client:
        assert client.get(endpoint).status_code == 200
    sink.assert_not_called()


def test_sink_failure_does_not_mask_original_error(sink, mocker: MockerFixture):
    sink.side_effect = RuntimeError('telemetry unavailable')
    mocker.patch.object(socket, 'create_connection', side_effect=ConnectionRefusedError(errno.ECONNREFUSED, 'fixture'))
    check = NeutralCheck('synthetic_http', {}, [{'skip_proxy': True, 'http_backend': 'httpx2', 'http_telemetry': True}])
    with closing(check.http) as client, pytest.raises(HTTPClientConnectionError):
        client.get('http://127.0.0.1:1')
    assert sink.call_count == 3
