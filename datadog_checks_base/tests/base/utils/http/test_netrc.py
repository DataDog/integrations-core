# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from datadog_checks.base import AgentCheck

from .common import RequestsTransport

pytestmark = [pytest.mark.unit]

URL = 'http://private.example.test/data?key=sensitive'


@pytest.fixture
def netrc_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
    check.check_id = 'example:123'
    for _ in range(2):
        for _ in range(3):
            transport.respond()
        assert check.run() == ''
        [warning] = check.get_warnings()
        assert 'netrc' in warning and 'deprecated' in warning
        assert warning in caplog.text

    assert transport.requests[0].headers['Authorization'] == 'Basic dXNlcjpwYXNz'
    first, second = datadog_agent._sent_reported_issues['example']
    assert first['id'] == second['id']
    assert first['issue_type'] == 'netrc_authentication_deprecated'
    assert 'example' in first['title']
    assert 'restart' in first['remediation']['steps'][-1]['text']
    for private in ('private.example.test', 'sensitive', 'dXNlcjpwYXNz', 'user:pass'):
        assert private not in str(first) + warning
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


@pytest.mark.parametrize('follow,disable', [(True, False), (False, False), (True, True)])
def test_netrc_on_redirect(transport: RequestsTransport, datadog_agent: Any, follow: bool, disable: bool):
    class Check(AgentCheck):
        AGNOSTIC_HTTP_CLIENT = True

        def check(self, instance: dict) -> None:
            client = self.create_http_client()
            if disable:
                client.disable_auth()
            client.get('http://other.example.test/', allow_redirects=follow)

    check = Check('example', {}, [{'username': 'explicit', 'password': 'secret', 'persist_connections': True}])
    check.check_id = 'example:123'
    transport.respond(status_code=302, headers={'Location': URL})
    transport.respond()
    assert check.run() == ''
    assert len(transport.requests) == (2 if follow else 1)
    if follow and not disable:
        assert transport.requests[-1].headers['Authorization'] == 'Basic dXNlcjpwYXNz'
        assert len(check.get_warnings()) == 1
        assert len(datadog_agent._sent_reported_issues['example']) == 1
    else:
        assert not check.get_warnings()
        assert not datadog_agent._sent_reported_issues


def test_explicit_auth_preempts_netrc(transport: RequestsTransport, datadog_agent: Any):
    class Check(AgentCheck):
        def check(self, instance: dict) -> None:
            self.http.get(URL, auth=('user', 'pass'))

    check = Check('example', {}, [{}])
    transport.respond()
    assert check.run() == ''
    assert transport.requests[0].headers['Authorization'] == 'Basic dXNlcjpwYXNz'
    assert not check.get_warnings()
    assert not datadog_agent._sent_reported_issues


def test_netrc_reporting_failure_does_not_fail_check(transport: RequestsTransport):
    class Check(AgentCheck):
        def check(self, instance: dict) -> None:
            self.http.get(URL)

    check = Check('example', {}, [{}])
    check.check_id = 'example:123'
    transport.respond()
    with mock.patch.object(check, 'report_issue', side_effect=RuntimeError('bridge failure')):
        assert check.run() == ''
    assert len(check.get_warnings()) == 1


class IsolatedCheck(AgentCheck):
    def check(self, instance: dict) -> None:
        transport = RequestsTransport()
        transport.respond()
        self.http.session.mount('http://', transport)
        self.http.trust_env = instance['trust_env']
        self.http.get(URL, persist=True)


def test_isolated_netrc_use_reaches_parent(netrc_file: None, datadog_agent: Any):
    check = IsolatedCheck('example', {}, [{'process_isolation': True, 'trust_env': True}])
    check.check_id = 'example:123'
    assert check.run() == ''
    [issue] = datadog_agent._sent_reported_issues['example']
    assert len(check.get_warnings()) == 1

    check.instance['trust_env'] = False
    assert check.run() == ''
    assert not check.get_warnings()
    assert datadog_agent._sent_resolved_issues == [issue['id']]
