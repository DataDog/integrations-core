# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
import copy
import re
import time

import mock
import pytest

from datadog_checks.base import AgentCheck
from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.base.utils.http_exceptions import HTTPClientConnectionError, HTTPClientTimeoutError
from datadog_checks.openstack.openstack import (
    IncompleteAuthScope,
    IncompleteConfig,
    IncompleteIdentity,
    KeystoneCatalog,
    OpenStackCheck,
    OpenStackProjectScope,
    OpenStackUnscoped,
)

from . import common

instances = common.MOCK_CONFIG['instances']
instance = common.MOCK_CONFIG['instances'][0]
instance['tags'] = ['optional:tag1']
init_config = common.MOCK_CONFIG['init_config']
openstack_check = OpenStackCheck('openstack', init_config, instances=[instance])


KEYSTONE_URL = 'https://keystone.example.test'
KEYSTONE_TOKENS_URL = f'{KEYSTONE_URL}/v3/auth/tokens'
KEYSTONE_PROJECTS_URL = f'{KEYSTONE_URL}/v3/auth/projects'


def _test_bad_auth_scope(scope):
    with pytest.raises(IncompleteAuthScope):
        OpenStackProjectScope.get_auth_scope(scope)


def _test_bad_user(user):
    with pytest.raises(IncompleteIdentity):
        OpenStackProjectScope.get_user_identity(user)


def test_get_auth_scope():
    for scope in common.BAD_AUTH_SCOPES:
        _test_bad_auth_scope(scope)

    for scope in common.GOOD_UNSCOPED_AUTH_SCOPES:
        auth_scope = OpenStackProjectScope.get_auth_scope(scope)
        assert auth_scope is None
        auth_scope = OpenStackUnscoped.get_auth_scope(scope)

        assert auth_scope is None

    for scope in common.GOOD_AUTH_SCOPES:
        auth_scope = OpenStackProjectScope.get_auth_scope(scope)

        # Should pass through unchanged
        assert auth_scope == scope.get('auth_scope')


def test_get_user_identity():
    for user in common.BAD_USERS:
        _test_bad_user(user)

    for user in common.GOOD_USERS:
        parsed_user = OpenStackProjectScope.get_user_identity(user)
        assert parsed_user == {'methods': ['password'], 'password': user}


def test_from_config(fake_http, fake_http_response):
    init_config = {'keystone_server_url': KEYSTONE_URL, 'nova_api_version': 'v2'}
    instance_config = {
        'user': common.GOOD_USERS[0]['user'],
        'auth_scope': common.GOOD_AUTH_SCOPES[0]['auth_scope'],
        'append_tenant_id': True,
    }

    with pytest.raises(IncompleteConfig):
        OpenStackProjectScope.from_config(init_config, {}, fake_http)

    fake_http_response(
        KEYSTONE_TOKENS_URL,
        method='POST',
        json_data=common.EXAMPLE_AUTH_RESPONSE,
        headers={'X-Subject-Token': 'project-token'},
    )
    scope = OpenStackProjectScope.from_config(init_config, instance_config, fake_http)

    assert scope.auth_token == 'project-token'
    assert scope.tenant_id == 'test_project_id'
    assert scope.service_catalog.nova_endpoint == 'http://10.0.2.15:8773/test_project_id'


@pytest.mark.parametrize(
    'http_config, auth_verify, api_verify, use_proxy',
    [
        pytest.param({}, False, True, True, id='defaults'),
        pytest.param({'ssl_verify': True}, True, True, True, id='verify-both'),
        pytest.param({'ssl_verify': False, 'use_agent_proxy': False}, False, False, False, id='disable-tls-and-proxy'),
    ],
)
def test_http_client_configuration(datadog_agent, monkeypatch, http_config, auth_verify, api_verify, use_proxy):
    agent_proxy = {'https': 'http://proxy.example.test:8080'}
    monkeypatch.setitem(datadog_agent._config, 'proxy', agent_proxy)
    check = OpenStackCheck('openstack', {'keystone_server_url': KEYSTONE_URL, **http_config}, [instance])

    for client, verify in ((check._auth_http, auth_verify), (check._api_http, api_verify)):
        assert client.tls_config['tls_verify'] is verify
        assert client.options['proxies'] == (agent_proxy if use_proxy else None)


def test_unscoped_from_config():
    init_config = {'keystone_server_url': KEYSTONE_URL, 'nova_api_version': 'v2'}
    good_instance_config = common.GOOD_USERS[0]

    auth_http = FakeHTTPClient()
    auth_http.register_response(
        'POST', KEYSTONE_TOKENS_URL, FakeHTTPResponse(headers={'X-Subject-Token': 'unscoped-token'})
    )
    api_http = FakeHTTPClient()
    api_http.register_response(
        'GET',
        KEYSTONE_PROJECTS_URL,
        FakeHTTPResponse(json_result=common.EXAMPLE_PROJECTS_RESPONSE),
        match_options={'headers': {'X-Auth-Token': 'unscoped-token'}},
    )
    api_http.register_response(
        'POST',
        KEYSTONE_TOKENS_URL,
        FakeHTTPResponse(json_result=common.EXAMPLE_AUTH_RESPONSE, headers={'X-Subject-Token': 'project-token'}),
    )

    scope = OpenStackUnscoped.from_config(init_config, good_instance_config, auth_http, api_http)

    assert scope.auth_token == 'unscoped-token'
    [project_scope] = scope.project_scope_map.values()
    assert project_scope.auth_token == 'project-token'
    assert project_scope.tenant_id == '263fd9'


def test_get_nova_endpoint():
    assert (
        KeystoneCatalog.get_nova_endpoint(common.EXAMPLE_AUTH_RESPONSE)
        == 'http://10.0.2.15:8774/v2.1/0850707581fe4d738221a72db0182876'
    )
    assert (
        KeystoneCatalog.get_nova_endpoint(common.EXAMPLE_AUTH_RESPONSE, nova_api_version='v2')
        == 'http://10.0.2.15:8773/'
    )


def test_get_neutron_endpoint():
    assert KeystoneCatalog.get_neutron_endpoint(common.EXAMPLE_AUTH_RESPONSE) == 'http://10.0.2.15:9292'


def test_from_auth_response():
    catalog = KeystoneCatalog.from_auth_response(common.EXAMPLE_AUTH_RESPONSE, 'v2.1')
    assert isinstance(catalog, KeystoneCatalog)
    assert catalog.neutron_endpoint == 'http://10.0.2.15:9292'
    assert catalog.nova_endpoint == 'http://10.0.2.15:8774/v2.1/0850707581fe4d738221a72db0182876'


def test_catalog_fallback_uses_configured_client(fake_http, fake_http_response):
    fake_http_response(
        f'{KEYSTONE_URL}/v3/auth/catalog',
        json_data={'catalog': common.EXAMPLE_AUTH_RESPONSE['token']['catalog']},
        match_options={'headers': {'X-Auth-Token': 'unscoped-token'}},
    )

    catalog = KeystoneCatalog.from_auth_response(
        {}, 'v2.1', keystone_server_url=KEYSTONE_URL, auth_token='unscoped-token', http=fake_http
    )

    assert catalog.neutron_endpoint == 'http://10.0.2.15:9292'
    [request] = fake_http.requests
    assert request.options.keys().isdisjoint({'verify', 'proxies'})


def test_ensure_auth_scope(aggregator, fake_http, fake_http_response):
    check = OpenStackCheck('openstack', {'keystone_server_url': KEYSTONE_URL}, [instance])
    fake_http_response(
        KEYSTONE_TOKENS_URL,
        method='POST',
        json_data=common.EXAMPLE_AUTH_RESPONSE,
        headers={'X-Subject-Token': 'project-token'},
    )
    scope = check.ensure_auth_scope(instance)

    assert scope.auth_token == 'project-token'
    assert check.get_scope_for_instance(instance) == scope
    aggregator.assert_service_check(
        OpenStackCheck.IDENTITY_API_SC, status=AgentCheck.OK, tags=['optional:tag1', f'server:{KEYSTONE_URL}']
    )

    headers = {'X-Auth-Token': 'project-token'}
    fake_http_response(scope.service_catalog.nova_endpoint, match_options={'headers': headers})
    fake_http.register_response(
        'GET',
        scope.service_catalog.neutron_endpoint,
        HTTPClientTimeoutError('timed out'),
        match_options={'headers': headers},
    )
    check._send_api_service_checks(scope, ['optional:tag1'])

    aggregator.assert_service_check(OpenStackCheck.COMPUTE_API_SC, status=AgentCheck.OK)
    aggregator.assert_service_check(OpenStackCheck.NETWORK_API_SC, status=AgentCheck.CRITICAL)

    check._current_scope = scope
    url = f'{scope.service_catalog.nova_endpoint}/os-hypervisors'
    fake_http_response(url, status_code=401, json_data={'error': 'token expired'})
    check._make_request_with_auth_fallback(url, headers)

    with pytest.raises(KeyError):
        check.get_scope_for_instance(instance)


def test_parse_uptime_string():
    uptime_parsed = openstack_check._parse_uptime_string(
        ' 16:53:48 up 1 day, 21:34,  3 users,  load average: 0.04, 0.14, 0.19\n'
    )
    assert uptime_parsed.get('loads') == [0.04, 0.14, 0.19]


def test_cache_utils():
    openstack_check.CACHE_TTL['aggregates'] = 1
    expected_aggregates = {'hyp_1': ['aggregate:staging', 'availability_zone:test']}

    with mock.patch(
        'datadog_checks.openstack.OpenStackCheck.get_all_aggregate_hypervisors', return_value=expected_aggregates
    ):
        assert openstack_check._get_and_set_aggregate_list() == expected_aggregates
        time.sleep(1.5)
        assert openstack_check._is_expired('aggregates')


@mock.patch('datadog_checks.openstack.OpenStackCheck.get_all_servers', return_value=common.ALL_SERVER_DETAILS)
def test_server_exclusion(*args):
    """
    Exclude servers using regular expressions.
    """
    openstackCheck = OpenStackCheck(
        "test",
        {
            'keystone_server_url': 'http://10.0.2.15:5000',
            'ssl_verify': False,
            'exclude_server_ids': common.EXCLUDED_SERVER_IDS,
        },
        instances=instances,
    )

    # Retrieve servers
    openstackCheck.server_details_by_id = copy.deepcopy(common.ALL_SERVER_DETAILS)
    i_key = "test_instance"
    server_ids = openstackCheck.get_servers_managed_by_hypervisor(i_key, False, False)

    # Assert
    # .. 1 out of 4 server ids filtered
    assert len(server_ids) == 1

    # Ensure the server IDs filtered are the ones expected
    for server_id in server_ids:
        assert server_id in common.FILTERED_SERVER_ID


@mock.patch('datadog_checks.openstack.OpenStackCheck.get_all_network_ids', return_value=common.ALL_IDS)
def test_network_exclusion(*args):
    """
    Exclude networks using regular expressions.
    """
    with mock.patch(
        'datadog_checks.openstack.OpenStackCheck.get_stats_for_single_network'
    ) as mock_get_stats_single_network:
        openstack_check.exclude_network_id_rules = {re.compile(rule) for rule in common.EXCLUDED_NETWORK_IDS}

        # Retrieve network stats
        openstack_check.get_network_stats([])

        # Assert
        # .. 1 out of 4 network filtered in
        assert mock_get_stats_single_network.call_count == 1
        assert mock_get_stats_single_network.call_args[0][0] == common.FILTERED_NETWORK_ID

        # cleanup
        openstack_check.exclude_network_id_rules = set()


@mock.patch(
    'datadog_checks.openstack.OpenStackCheck._make_request_with_auth_fallback', return_value=common.MOCK_NOVA_SERVERS
)
@mock.patch(
    'datadog_checks.openstack.OpenStackCheck.get_nova_endpoint',
    return_value="http://10.0.2.15:8774/v2.1/0850707581fe4d738221a72db0182876",
)
@mock.patch('datadog_checks.openstack.OpenStackCheck.get_auth_token', return_value="test_auth_token")
@mock.patch('datadog_checks.openstack.OpenStackCheck.get_project_name_from_id', return_value="tenant-1")
def test_cache_between_runs(self, *args):
    """
    Ensure the cache contains the expected VMs between check runs.
    """

    openstackCheck = OpenStackCheck(
        "test",
        {
            'keystone_server_url': 'http://10.0.2.15:5000',
            'ssl_verify': False,
            'exclude_server_ids': common.EXCLUDED_SERVER_IDS,
        },
        instances=instances,
    )

    # Start off with a list of servers
    openstackCheck.server_details_by_id = copy.deepcopy(common.ALL_SERVER_DETAILS)
    i_key = "test_instance"

    # Update the cached list of servers based on what the endpoint returns
    cached_servers = openstackCheck.get_all_servers(i_key, False)

    assert 'server-1' not in cached_servers
    assert 'server_newly_added' in cached_servers


@pytest.mark.parametrize(
    'init_config, instances, exception',
    [
        pytest.param(
            {
                'keystone_server_url': 'http://10.0.2.15:5000',
                'ssl_verify': False,
            },
            [{}],
            r'datadog_checks.base.errors.ConfigurationError: Detected 2 errors',
            id="empty instance",
        ),
        pytest.param(
            {
                'keystone_server_url': 'http://10.0.2.15:5000',
                'ssl_verify': False,
            },
            [{'name': 'test'}],
            r'datadog_checks.base.errors.ConfigurationError: Detected 1 error',
            id="no user",
        ),
        pytest.param(
            {
                'keystone_server_url': 'http://10.0.2.15:5000',
                'ssl_verify': False,
            },
            [{'user': {'name': 'test'}}],
            r'datadog_checks.base.errors.ConfigurationError: Detected 1 error',
            id="no name",
        ),
        pytest.param(
            {
                'keystone_server_url': 'http://10.0.2.15:5000',
                'ssl_verify': False,
            },
            [{'user': {'name': 'test', 'password': 'pass', 'domain': {'id': 'test'}}, 'name': 'test'}],
            None,
            id="valid",
        ),
    ],
)
def test_config(dd_run_check, init_config, instances, exception, caplog, fake_http):
    check = OpenStackCheck("test", init_config, instances)

    if exception is not None:
        with pytest.raises(Exception, match=exception):
            dd_run_check(check)
    else:
        fake_http.register_response(
            'POST', f'{init_config["keystone_server_url"]}/v3/auth/tokens', HTTPClientConnectionError('unreachable')
        )
        dd_run_check(check)
        assert "The agent could not contact the specified identity server" in caplog.text
