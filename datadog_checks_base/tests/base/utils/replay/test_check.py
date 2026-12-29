# (C) Datadog, Inc. 2022-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import logging
import subprocess
import sys
from contextlib import closing
from http import HTTPStatus
from io import BytesIO
from textwrap import dedent
from unittest.mock import patch

import httpx2
import pytest
import requests
from urllib3 import util as urllib3_util

from datadog_checks.base import AgentCheck
from datadog_checks.base.constants import ServiceCheck
from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.stubs.datadog_agent import DatadogAgentStub
from datadog_checks.base.utils.http import create_http_client
from datadog_checks.base.utils.replay.constants import EnvVars


class ReplayCheck(AgentCheck):
    __NAMESPACE__ = 'replay'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.redirecting = not self.instance.get('process_isolation', self.init_config.get('process_isolation', False))
        self.tags = ['redirecting:{}'.format(str(self.redirecting).lower())]
        self.tags.extend(self.instance.get('tags', []))
        self.tags.extend(self.init_config.get('tags', []))

        self.check_initializations.append(self.initialize)

    def initialize(self):
        self.gauge('initialize', 0, tags=self.tags)
        self.log.debug('Initializing - %s - %s', self.name, self.check_id)

    def check(self, _):
        self.gauge('metric', 0, tags=self.tags)
        self.service_check('sc', ServiceCheck.OK if self.redirecting else ServiceCheck.CRITICAL, tags=self.tags)
        self.log.debug('Metric count: %d', 42)
        self.log.debug('Test log: %s', 'test')
        self.set_external_tags([('myhost', {'src': ['tag:val']})])


@pytest.mark.parametrize(
    'init_config, instance_config',
    [
        pytest.param(
            {'tags': ['bar:baz']}, {'process_isolation': True, 'tags': ['foo:bar']}, id='Instance-level config'
        ),
        pytest.param({'tags': ['bar:baz'], 'process_isolation': True}, {'tags': ['foo:bar']}, id='Init-level config'),
    ],
)
def test_replay_all(caplog, dd_run_check, aggregator, datadog_agent, init_config, instance_config):
    datadog_agent._config['log_level'] = 'debug'

    check = ReplayCheck('replay', init_config, [instance_config])
    check.check_id = 'test:123'

    with caplog.at_level(logging.DEBUG):
        dd_run_check(check)

    expected_tags = ['redirecting:true', 'bar:baz', 'foo:bar']

    aggregator.assert_metric('replay.initialize', 0, count=1, tags=expected_tags)
    aggregator.assert_metric('replay.metric', 0, count=1, tags=expected_tags)
    aggregator.assert_service_check('replay.sc', ServiceCheck.OK, count=1, tags=expected_tags)
    aggregator.assert_all_metrics_covered()

    captured_logs = {(level, message) for _, level, message in caplog.record_tuples}
    assert (logging.DEBUG, 'Initializing - replay - test:123') in captured_logs
    assert (logging.DEBUG, 'Metric count: 42') in captured_logs

    datadog_agent.assert_external_tags('myhost', {'src': ['tag:val']})
    datadog_agent.assert_external_tags_count(1)


def test_replay_import_preserves_insecure_request_warnings():
    script = dedent('''
        import warnings

        from urllib3.exceptions import InsecureRequestWarning

        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter('always', InsecureRequestWarning)
            from datadog_checks.base.utils.replay import execute

            warnings.warn('synthetic warning', InsecureRequestWarning)

        assert any(record.category is InsecureRequestWarning for record in recorded)
    ''')
    subprocess.run([sys.executable, '-c', script], check=True, timeout=15)


class ReplayHTTPClientCheck(AgentCheck):
    def check(self, instance: dict) -> None:
        options = {'backend': instance['backend']} if 'backend' in instance else {}
        requests_response = requests.Response()
        requests_response.status_code = HTTPStatus.OK
        requests_response.raw = BytesIO()
        with (
            closing(create_http_client({'skip_proxy': True}, {}, agnostic=True, **options)) as client,
            patch.object(requests.adapters.HTTPAdapter, 'send', return_value=requests_response),
            patch.object(httpx2.HTTPTransport, 'handle_request', return_value=httpx2.Response(HTTPStatus.NO_CONTENT)),
            client.get('http://example.invalid/', stream=True) as response,
        ):
            self.gauge('response_status', response.status_code)


@pytest.mark.parametrize(
    ('configured', 'injected', 'backend', 'status'),
    [
        pytest.param(True, False, 'httpx2', None, id='configured'),
        pytest.param(False, True, 'httpx2', None, id='injection-still-active'),
        pytest.param(False, False, 'httpx2', HTTPStatus.NO_CONTENT, id='opt-in-allowed-with-stale-env-bit'),
        pytest.param(True, False, None, HTTPStatus.OK, id='requests-default'),
        pytest.param(False, True, 'requests', HTTPStatus.OK, id='requests-explicit'),
    ],
)
def test_replay_preserves_http_backend_policy(
    configured: bool,
    injected: bool,
    backend: str | None,
    status: HTTPStatus | None,
    datadog_agent: DatadogAgentStub,
    monkeypatch: pytest.MonkeyPatch,
    aggregator: AggregatorStub,
):
    monkeypatch.setitem(datadog_agent._config, 'use_boringssl', configured)
    monkeypatch.setattr(urllib3_util, 'IS_PYOPENSSL', injected)
    if backend == 'httpx2' and status is not None:
        # A parent's environment is not authoritative for the next child's provider restriction.
        monkeypatch.setenv(EnvVars.HTTPX2_TLS_PROVIDER_RESTRICTED, '1')
    instance = {'process_isolation': True, 'backend': backend} if backend else {'process_isolation': True}
    check = ReplayHTTPClientCheck('replay_http_client', {}, [instance])

    result = check.run()

    if status is None:
        assert result, 'The isolated check selected httpx2 despite the parent TLS provider restriction'
        message = json.loads(result)[0]['message']
        assert 'httpx2' in message
        assert ('use_boringssl' if configured else 'PyOpenSSL') in message
        aggregator.assert_metric('response_status', count=0)
    else:
        assert not result
        aggregator.assert_metric('response_status', status, count=1)


class ReplayCheckBadLog(AgentCheck):
    __NAMESPACE__ = 'replay'

    def check(self, _):
        self.log.debug('TypeError format: %d', 'not_a_number')
        self.log.debug('OverflowError format: %c', 2**32)
        self.log.info('Replayed ok with %d arg', 1)


def test_replay_skips_invalid_log_format(caplog, dd_run_check, aggregator, datadog_agent):
    datadog_agent._config['log_level'] = 'debug'

    check = ReplayCheckBadLog('replay', {}, [{'process_isolation': True}])
    check.check_id = 'test:123'

    with caplog.at_level(logging.DEBUG):
        dd_run_check(check)

    assert 'TypeError format' not in caplog.text
    assert 'OverflowError format' not in caplog.text
    assert 'Replayed ok with 1 arg' in caplog.text


class SlowReplayCheck(AgentCheck):
    __NAMESPACE__ = 'slow_replay'

    def check(self, _):
        import time

        time.sleep(9999)


def test_replay_timeout(caplog, dd_run_check):
    instance = {'process_isolation': True, 'process_isolation_timeout': 1}
    check = SlowReplayCheck('slow_replay', {}, [instance])

    with caplog.at_level(logging.ERROR):
        dd_run_check(check)

    assert 'Check timed out' in caplog.text


class FailingReplayCheck(AgentCheck):
    __NAMESPACE__ = 'failing_replay'

    def check(self, _):
        raise Exception('Failure in the isolated process')


def test_replay_reports_child_error():
    check = FailingReplayCheck('failing_replay', {}, [{'process_isolation': True}])

    error = json.loads(check.run())[0]

    assert error['message'] == 'Failure in the isolated process'
    assert 'in check' in error['traceback']
