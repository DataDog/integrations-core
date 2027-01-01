# (C) Datadog, Inc. 2022-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import logging

import pytest

from datadog_checks.base import AgentCheck
from datadog_checks.base.constants import ServiceCheck
from datadog_checks.base.utils.models.validation.security import validate_require_trusted_provider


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


class ProviderCheck(AgentCheck):
    __NAMESPACE__ = 'replay'

    def check(self, _):
        self.gauge('provider', 0, tags=['provider:{}'.format(self.provider)])


def test_isolated_process_sees_the_config_provider(dd_run_check, aggregator):
    """Trusted-provider validation in the isolated process judges the provider the Agent assigned."""
    check = ProviderCheck('replay', {}, [{'process_isolation': True}])
    check.check_id = 'test:123'
    check.provider = 'file'

    dd_run_check(check)

    aggregator.assert_metric('replay.provider', tags=['provider:file'], count=1)


class CommandFieldCheck(AgentCheck):
    __NAMESPACE__ = 'replay'

    def check(self, _):
        allowed = validate_require_trusted_provider('varnishstat', '/usr/sbin/varnishstat', self.security_config)
        self.gauge('command_field', 0, tags=['allowed:{}'.format(str(allowed).lower())])


@pytest.mark.parametrize(
    'provider, allowed',
    [pytest.param('file', True, id='trusted provider'), pytest.param('kubernetes', False, id='untrusted provider')],
)
def test_isolated_process_judges_command_fields_by_the_assigned_provider(
    dd_run_check, aggregator, datadog_agent, monkeypatch, provider, allowed
):
    """With the Agent's defaults, a command field from trusted configuration must load in the isolated process."""
    agent_defaults = {
        'integration_ignore_untrusted_file_params': False,
        'integration_trusted_providers': ['file', 'remote-config'],
        'integration_file_paths_allowlist': [],
        'integration_security_excluded_checks': [],
    }
    for key, value in agent_defaults.items():
        monkeypatch.setitem(datadog_agent._config, key, value)
    check = CommandFieldCheck('replay', {}, [{'process_isolation': True}])
    check.check_id = 'test:123'
    check.provider = provider

    dd_run_check(check)

    aggregator.assert_metric('replay.command_field', tags=['allowed:{}'.format(str(allowed).lower())], count=1)
