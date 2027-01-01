# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any
from unittest import mock

import pytest
from requests.exceptions import ConnectionError

from datadog_checks.base import AgentCheck
from datadog_checks.base.log import CheckLogFormatter
from datadog_checks.base.utils.discovery import Service
from datadog_checks.base.utils.http import create_http_client

from .common import RequestsTransport

pytestmark = [pytest.mark.unit]

URL = 'http://private.example.test/data?key=sensitive'


@pytest.fixture
def netrc_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    netrc = tmp_path / 'netrc'
    netrc.write_text('machine private.example.test login user password pass\n')
    monkeypatch.setenv('NETRC', str(netrc))


@pytest.fixture
def transport(netrc_file: None, monkeypatch: pytest.MonkeyPatch) -> RequestsTransport:
    transport = RequestsTransport()
    monkeypatch.setattr('requests.Session.get_adapter', lambda self, url: transport)
    return transport


def test_netrc_issue_lifecycle(transport: RequestsTransport, datadog_agent: Any, caplog: pytest.LogCaptureFixture):
    class Check(AgentCheck):
        def check(self, instance: dict) -> None:
            self.http.get(URL)
            self.http.get(URL)
            self.http.get('http://other.example.test/')

    check = Check('example', {}, [{'headers': {'Authorization': 'Bearer configured'}}])
    check.check_id = 'example:https://internal.example.test:8443/private:123'
    for _ in range(2):
        for _ in range(3):
            transport.respond()
        assert check.run() == ''
        [warning] = check.get_warnings()
        assert 'netrc' in warning and 'deprecated' in warning

    [warning_record] = [record for record in caplog.records if record.getMessage() == warning]
    formatted_warning = CheckLogFormatter().format(warning_record)
    assert transport.requests[0].headers['Authorization'] == 'Basic dXNlcjpwYXNz'

    other_check = Check('example', {}, [{}])
    other_check.check_id = 'example:456'
    for _ in range(3):
        transport.respond()
    assert other_check.run() == ''

    first, second, other = datadog_agent._sent_reported_issues['example']
    assert other['id'] != first['id']
    assert first['id'] == second['id']
    assert first['issue_type'] == 'netrc_authentication_deprecated'
    assert 'example' in first['title']
    steps = [step['text'] for step in first['remediation']['steps']]
    assert 'restart' in steps[-1]
    for guidance in (warning, ' '.join(steps)):
        assert 'destination' in guidance and 'complete certificate chain' in guidance
    for private in ('private.example.test', 'internal.example.test', 'sensitive', 'dXNlcjpwYXNz', 'user:pass'):
        assert private not in str(first) + formatted_warning
    assert not datadog_agent._sent_resolved_issues

    with mock.patch.object(check, 'check', side_effect=RuntimeError('incomplete run')):
        assert 'incomplete run' in check.run()
    assert not datadog_agent._sent_resolved_issues

    check.http.trust_env = False
    for _ in range(3):
        transport.respond()
    assert check.run() == ''
    assert transport.requests[-2].headers['Authorization'] == 'Bearer configured'
    assert not check.get_warnings()
    assert datadog_agent._sent_resolved_issues == [first['id']]

    caplog.clear()
    check.http.trust_env = True
    for _ in range(3):
        transport.respond()
    assert check.run() == ''
    assert caplog.messages.count(warning) == 1
    assert check.get_warnings() == [warning]


def test_netrc_issue_is_scoped_to_the_agent(transport: RequestsTransport, datadog_agent: Any):
    class Check(AgentCheck):
        def check(self, instance: dict) -> None:
            self.http.get(URL)

    checks = []
    for hostname in ('agent-a.example.test', 'agent-b.example.test'):
        with mock.patch.object(datadog_agent, 'get_hostname', return_value=hostname):
            check = Check('example', {}, [{}])
            check.check_id = 'example:123'
            transport.respond()
            assert check.run() == ''
            checks.append(check)

    first, second = datadog_agent._sent_reported_issues['example']
    assert first['id'] != second['id']

    with mock.patch.object(datadog_agent, 'get_hostname', return_value='agent-a.example.test'):
        checks[0].http.trust_env = False
        transport.respond()
        assert checks[0].run() == ''
    assert datadog_agent._sent_resolved_issues == [first['id']]


def test_netrc_use_during_finalization_reaches_next_run(transport: RequestsTransport, datadog_agent: Any):
    class Check(AgentCheck):
        def check(self, instance: dict) -> None:
            if instance['send']:
                self.http.get(URL)

    check = Check('example', {}, [{'send': True}])
    check.check_id = 'example:123'
    transport.respond()
    transport.respond()
    report_issue = check.report_issue

    with ThreadPoolExecutor(max_workers=1) as executor:

        def report_while_sending(**kwargs: Any) -> None:
            report_issue(**kwargs)
            executor.submit(check.http.get, URL).result(timeout=5)

        with mock.patch.object(check, 'report_issue', side_effect=report_while_sending):
            assert check.run() == ''

    check.instance['send'] = False
    assert check.run() == ''
    first, second = datadog_agent._sent_reported_issues['example']
    assert second['id'] == first['id']
    assert not datadog_agent._sent_resolved_issues


def test_fresh_check_resolves_persisted_netrc_issue(transport: RequestsTransport, datadog_agent: Any):
    class Check(AgentCheck):
        def check(self, instance: dict) -> None:
            self.http.get(URL)

    check = Check('example', {}, [{}])
    check.check_id = 'example:123'
    transport.respond()
    assert check.run() == ''
    [issue] = datadog_agent._sent_reported_issues['example']

    restarted_check = Check('example', {}, [{}])
    restarted_check.check_id = check.check_id
    restarted_check.http.trust_env = False
    transport.raise_exception(ConnectionError('endpoint unavailable'))
    assert 'endpoint unavailable' in restarted_check.run()
    assert not datadog_agent._sent_resolved_issues

    for _ in range(2):
        transport.respond()
        assert restarted_check.run() == ''
    assert datadog_agent._sent_resolved_issues == [issue['id']]


def test_discovery_probe_does_not_report_netrc_issue(transport: RequestsTransport, datadog_agent: Any):
    class Check(AgentCheck):
        @classmethod
        def generate_configs(cls, service: Service) -> list[dict[str, Any]]:
            return [{'instances': [{}]}]

        def check(self, instance: dict) -> None:
            self.http.get(URL)

    transport.respond()
    assert Check.discover_config('{"id":"test","host":"private.example.test"}') == '[]'
    [request] = transport.requests
    assert request.headers['Authorization'] == 'Basic dXNlcjpwYXNz'
    assert not datadog_agent._sent_reported_issues


@pytest.mark.parametrize('follow,disable', [(True, False), (False, False), (True, True)])
def test_netrc_on_redirect(transport: RequestsTransport, follow: bool, disable: bool):
    on_netrc_used = mock.Mock()
    client = create_http_client(
        {'username': 'explicit', 'password': 'secret', 'persist_connections': True},
        {},
        agnostic=True,
        on_netrc_used=on_netrc_used,
    )
    if disable:
        client.disable_auth()
    transport.respond(status_code=302, headers={'Location': URL})
    transport.respond()
    client.get('http://other.example.test/', allow_redirects=follow)
    assert len(transport.requests) == (2 if follow else 1)
    if follow and not disable:
        assert transport.requests[-1].headers['Authorization'] == 'Basic dXNlcjpwYXNz'
        on_netrc_used.assert_called_once_with()
    else:
        on_netrc_used.assert_not_called()


def test_explicit_auth_preempts_netrc(transport: RequestsTransport):
    on_netrc_used = mock.Mock()
    client = create_http_client({}, {}, on_netrc_used=on_netrc_used)
    transport.respond()
    client.get(URL, auth=('explicit', 'secret'))
    assert transport.requests[0].headers['Authorization'] == 'Basic ZXhwbGljaXQ6c2VjcmV0'
    on_netrc_used.assert_not_called()


def test_netrc_use_is_reported_when_send_fails(transport: RequestsTransport):
    on_netrc_used = mock.Mock()
    client = create_http_client({}, {}, on_netrc_used=on_netrc_used)
    transport.raise_exception(ConnectionError('endpoint unavailable'))

    send = transport.send

    def send_after_observing(*args: Any, **kwargs: Any) -> Any:
        on_netrc_used.assert_called_once_with()
        return send(*args, **kwargs)

    with mock.patch.object(transport, 'send', side_effect=send_after_observing):
        with pytest.raises(ConnectionError, match='endpoint unavailable'):
            client.get(URL)

    assert transport.requests[0].headers['Authorization'] == 'Basic dXNlcjpwYXNz'
    on_netrc_used.assert_called_once_with()


def test_netrc_reporting_failure_does_not_fail_check(transport: RequestsTransport, caplog: pytest.LogCaptureFixture):
    class Check(AgentCheck):
        def check(self, instance: dict) -> None:
            self.http.get(URL)

    check = Check('example', {}, [{}])
    check.check_id = 'example:https://internal.example.test:8443/private:123'
    transport.respond()
    with (
        caplog.at_level(logging.DEBUG),
        mock.patch.object(check, 'report_issue', side_effect=RuntimeError('bridge failure')) as report_issue,
    ):
        assert check.run() == ''
    report_issue.assert_called_once()
    assert len(check.get_warnings()) == 1
    [failure] = [record for record in caplog.records if record.getMessage().startswith('Error updating the netrc')]
    assert 'internal.example.test' not in CheckLogFormatter().format(failure)


class IsolatedCheck(AgentCheck):
    def check(self, instance: dict) -> None:
        transport = RequestsTransport()
        transport.respond()
        self.http.session.mount('http://', transport)
        self.http.trust_env = instance['trust_env']
        self.http.get(URL, persist=True)
        if instance.get('hang'):
            time.sleep(60)


class ConcurrentReplayCheck(IsolatedCheck):
    def check(self, instance: dict) -> None:
        metric_written = Event()
        write = sys.stdout.write

        def send_from_worker() -> None:
            assert metric_written.wait(timeout=5)
            super(ConcurrentReplayCheck, self).check(instance)

        with ThreadPoolExecutor(max_workers=1) as executor:
            request = executor.submit(send_from_worker)

            def write_with_concurrent_send(text: str) -> int:
                size = write(text)
                if ':aggregator:' in text:
                    metric_written.set()
                    # Schedule the worker before any separate newline write can complete the metric frame.
                    if not text.endswith('\n'):
                        request.result(timeout=5)
                return size

            with mock.patch.object(sys.stdout, 'write', side_effect=write_with_concurrent_send):
                self.gauge('example.metric', 1)
            request.result(timeout=5)


def test_isolated_replay_preserves_metric_with_concurrent_netrc_use(netrc_file: None, aggregator: Any):
    check = ConcurrentReplayCheck('example', {}, [{'process_isolation': True, 'trust_env': True}])
    check.check_id = 'example:123'

    assert check.run() == ''
    aggregator.assert_metric('example.metric', 1, count=1)
    assert any('netrc' in warning for warning in check.get_warnings())


@pytest.fixture
def isolated_check(netrc_file: None) -> IsolatedCheck:
    check = IsolatedCheck('example', {}, [{'process_isolation': True, 'trust_env': True}])
    check.check_id = 'example:123'
    return check


def test_isolated_netrc_use_reaches_parent(isolated_check: IsolatedCheck, datadog_agent: Any):
    assert isolated_check.run() == ''
    [issue] = datadog_agent._sent_reported_issues['example']
    assert len(isolated_check.get_warnings()) == 1

    isolated_check.instance['trust_env'] = False
    assert isolated_check.run() == ''
    assert not isolated_check.get_warnings()
    assert datadog_agent._sent_resolved_issues == [issue['id']]


def test_isolated_timeout_preserves_netrc_issue(isolated_check: IsolatedCheck, datadog_agent: Any):
    assert isolated_check.run() == ''
    assert len(datadog_agent._sent_reported_issues['example']) == 1
    isolated_check.get_warnings()

    isolated_check.instance.update(trust_env=False, hang=True, process_isolation_timeout=3)
    assert isolated_check.run() == ''
    assert any('timed out' in warning for warning in isolated_check.get_warnings())
    assert not datadog_agent._sent_resolved_issues


def test_isolated_netrc_use_is_reported_before_timeout(isolated_check: IsolatedCheck, datadog_agent: Any):
    isolated_check.instance.update(hang=True, process_isolation_timeout=3)
    assert isolated_check.run() == ''
    warnings = isolated_check.get_warnings()
    assert any('timed out' in warning for warning in warnings)
    assert any('netrc' in warning for warning in warnings)
    assert len(datadog_agent._sent_reported_issues['example']) == 1
