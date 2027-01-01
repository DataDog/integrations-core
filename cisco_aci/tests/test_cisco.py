# (C) Datadog, Inc. 2010-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
import os
from copy import deepcopy

import pytest
from freezegun import freeze_time
from mock import MagicMock

from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.containers import hash_mutable
from datadog_checks.cisco_aci import CiscoACICheck
from datadog_checks.cisco_aci.api import Api, SessionWrapper

from . import common


def _patch_check_dependencies(monkeypatch, logins):
    for name in ('Tenant', 'Fabric', 'Capacity', 'Faults'):
        monkeypatch.setattr(f'datadog_checks.cisco_aci.cisco.{name}', MagicMock())

    class RecordingSessionWrapper(common.FakeSessionWrapper):
        def login(self, password):
            logins.append(self.aci_url)
            super().login(password)

    monkeypatch.setattr(Api, 'wrapper_factory', RecordingSessionWrapper)


def test_cisco(aggregator, fake_http):
    cisco_aci_check = CiscoACICheck(common.CHECK_NAME, {}, [common.CONFIG])
    api = Api(common.ACI_URLS, cisco_aci_check.http, common.USERNAME, password=common.PASSWORD, log=cisco_aci_check.log)
    api.wrapper_factory = common.FakeSessionWrapper
    cisco_aci_check._api_cache[hash_mutable(common.CONFIG)] = api
    cisco_aci_check.check({})

    check_tags = ['cisco']
    aggregator.assert_metric(
        'datadog.cisco_aci.check_interval',
        metric_type=aggregator.MONOTONIC_COUNT,
        count=1,
        tags=check_tags,
    )
    aggregator.assert_metric('datadog.cisco_aci.check_duration', metric_type=aggregator.GAUGE, count=1, tags=check_tags)
    assert cisco_aci_check.http.closed


def test_check_does_not_mutate_configured_aci_urls(monkeypatch, aggregator):
    instance = deepcopy(common.CONFIG)
    instance['aci_url'] = 'http://localhost'
    logins = []
    _patch_check_dependencies(monkeypatch, logins)

    check = CiscoACICheck(common.CHECK_NAME, {}, [instance])

    for _ in range(3):
        logins.clear()
        aggregator.reset()
        check.check({})

        assert instance['aci_urls'] == common.ACI_URLS
        assert logins == [common.ACI_URL, 'http://localhost']
        assert len(check._api_cache) == 1

    url_tags = [tag for tag in aggregator.service_checks('cisco_aci.can_connect')[0].tags if tag.startswith('url:')]
    assert sorted(url_tags) == sorted([f'url:{common.ACI_URL}', 'url:http://localhost'])


def test_check_handles_null_aci_urls(monkeypatch):
    instance = deepcopy(common.CONFIG)
    instance['aci_url'] = common.ACI_URL
    instance['aci_urls'] = None
    logins = []
    _patch_check_dependencies(monkeypatch, logins)

    check = CiscoACICheck(common.CHECK_NAME, {}, [instance])
    check.check({})

    assert instance['aci_urls'] is None
    assert logins == [common.ACI_URL]
    assert len(check._api_cache) == 1


def test_check_does_not_duplicate_aci_url_already_in_aci_urls(monkeypatch):
    instance = deepcopy(common.CONFIG)
    instance['aci_url'] = common.ACI_URL
    instance['aci_urls'] = [common.ACI_URL]
    logins = []
    _patch_check_dependencies(monkeypatch, logins)

    check = CiscoACICheck(common.CHECK_NAME, {}, [instance])
    check.check({})

    assert instance['aci_urls'] == [common.ACI_URL]
    assert logins == [common.ACI_URL]
    assert len(check._api_cache) == 1


def test_submit_telemetry_metrics(aggregator):
    cisco_aci_check = CiscoACICheck(common.CHECK_NAME, {}, [common.CONFIG])
    check_tags = ['cisco']

    start_time = 1326511294  # Saturday, January 14, 2012 3:21:34 AM GMT
    end_time = 1326511295  # Saturday, January 14, 2012 3:21:35 AM GMT

    with freeze_time("2012-01-14 03:21:35"):
        cisco_aci_check.submit_telemetry_metrics(start_time, check_tags)
        aggregator.assert_metric(
            'datadog.cisco_aci.check_interval',
            value=end_time,
            metric_type=aggregator.MONOTONIC_COUNT,
            count=1,
            tags=check_tags,
        )
        aggregator.assert_metric(
            'datadog.cisco_aci.check_duration', value=1, metric_type=aggregator.GAUGE, count=1, tags=check_tags
        )


@pytest.mark.parametrize(
    ' api_kwargs',
    [
        pytest.param({'password': common.PASSWORD}, id='login with password'),
        pytest.param(
            {'cert_name': 'foo', 'cert_key': open(os.path.join(common.CERTIFICATE_DIR, 'cert.pem'), 'rb').read()},
            id='login with cert',
        ),
    ],
)
def test_recover_from_expired_token(aggregator, api_kwargs):
    # First api answers with 403 to force the check to re-authenticate
    unauthentified_response = MagicMock(status_code=403)
    # Api answer when a request is being made to the login endpoint
    login_response = MagicMock()
    # Third api answer, when the check retries the initial endpoint but is now authenticated
    valid_response = MagicMock()
    valid_response.json = MagicMock(return_value={"foo": "bar"})
    http = MagicMock()
    http.post = MagicMock(side_effect=[login_response])
    http.get = MagicMock(side_effect=[unauthentified_response, valid_response])

    session_wrapper = SessionWrapper(aci_url=common.ACI_URL, http=http, log=MagicMock())
    session_wrapper.apic_cookie = "cookie"

    api = Api(common.ACI_URLS, http, common.USERNAME, **api_kwargs)

    api.sessions = {common.ACI_URL: session_wrapper}

    data = api.make_request("")

    # Assert that we retrieved the value from `valid_response.json()`
    assert data == {"foo": "bar"}

    get_calls = http.get._mock_call_args_list
    post_calls = http.post._mock_call_args_list

    # Assert that the first call was to the ACI_URL
    assert get_calls[0].args[0] == common.ACI_URL
    if 'password' in api_kwargs:
        # Assert that the second call was to the login endpoint
        assert 'aaaLogin.xml' in post_calls[0].args[0]

    # Assert that the last call was to the ACI_URL again
    assert get_calls[1].args[0] == common.ACI_URL

    # Assert session correctly renewed
    assert len(api.sessions) == 1  # check the number of sessions doesn't grow
    assert api.sessions[common.ACI_URL] != session_wrapper  # check session renewed

    # Assert cookie to check the session changed
    assert get_calls[0].kwargs['headers']['Cookie'] == 'cookie'
    assert get_calls[1].kwargs['headers']['Cookie'] != 'cookie'


@pytest.mark.parametrize(
    'extra_config, expected_http_kwargs',
    [
        pytest.param({'pwd': 'foobar'}, {'auth': (common.USERNAME, 'foobar'), 'verify': True}, id='new auth config'),
        pytest.param({'ssl_verify': True}, {'verify': True}, id='legacy ssl verify config True'),
        pytest.param({'ssl_verify': False}, {'verify': False}, id='legacy ssl verify config False'),
    ],
)
def test_config(aggregator, extra_config, expected_http_kwargs):
    instance = deepcopy(common.CONFIG_WITH_TAGS)
    instance.update(extra_config)
    check = CiscoACICheck(common.CHECK_NAME, {}, [instance])

    actual_options = {k: v for k, v in check.http.options.items() if k in expected_http_kwargs}
    assert expected_http_kwargs == actual_options


@pytest.mark.e2e
def test_e2e(dd_agent_check, aggregator, instance):
    with pytest.raises(Exception):
        dd_agent_check(instance)
    aggregator.assert_service_check("cisco_aci.can_connect", AgentCheck.CRITICAL)
