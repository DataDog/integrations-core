# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import pytest
from openstack.exceptions import NotFoundException

from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.openstack_controller import OpenStackControllerCheck
from datadog_checks.openstack_controller.legacy.api import ApiFactory

pytestmark = pytest.mark.unit

ROOT = 'http://127.0.0.1:8080'
NOVA = ROOT + '/compute/v2.1'
NEUTRON = ROOT + '/network'
CATALOG = [
    {'type': name, 'name': service, 'endpoints': [{'interface': 'public', 'url': endpoint}]}
    for name, service, endpoint in [('compute', 'nova', NOVA), ('network', 'neutron', NEUTRON)]
]


def test_legacy_direct_refreshes_token_after_401(fake_http, dd_run_check, aggregator):
    for token in ('first', 'second'):
        for scoped in (False, True):
            fake_http.register_response(
                'POST',
                f'{ROOT}/v3/auth/tokens',
                FakeHTTPResponse(
                    status_code=201,
                    headers={'X-Subject-Token': token if scoped else f'unscoped-{token}'},
                    json_result={'token': {'catalog': CATALOG, 'roles': [{'name': 'admin'}]}},
                ),
                once=True,
            )
    fake_http.register_response('GET', f'{ROOT}/v3/projects', FakeHTTPResponse(status_code=401), once=True)
    for url, data in [
        (f'{ROOT}/v3/auth/projects', {'projects': [{'id': 'monitoring', 'name': 'monitoring'}]}),
        (f'{ROOT}/v3/projects', {'projects': []}),
        (NOVA, {}),
        (NEUTRON, {}),
        (f'{NOVA}/servers/detail', {'servers': []}),
        (f'{NOVA}/os-hypervisors/detail', {'hypervisors': []}),
    ]:
        fake_http.register_response('GET', url, FakeHTTPResponse(json_result=data))
    check = OpenStackControllerCheck(
        'openstack_controller',
        {},
        [
            {
                'name': 'legacy',
                'keystone_server_url': ROOT,
                'user': {'name': 'probe', 'password': 'synthetic', 'domain': {'id': 'default'}},
                'collect_network_metrics': False,
            }
        ],
    )

    dd_run_check(check)
    assert check.http.get_header('X-Auth-Token') == 'first'
    dd_run_check(check)

    fake_http.assert_all_responses_consumed()
    assert check.http.get_header('X-Auth-Token') == 'second'
    payloads = [req.options['json']['auth'] for req in fake_http.requests if req.method == 'POST']
    assert [payload['scope'] for payload in payloads] == [
        'unscoped',
        {'project': {'id': 'monitoring'}},
        'unscoped',
        {'project': {'id': 'monitoring'}},
    ]
    assert [payloads[index]['identity']['token']['id'] for index in (1, 3)] == ['unscoped-first', 'unscoped-second']
    aggregator.assert_service_check('openstack.keystone.api.up', status=check.OK)
    aggregator.assert_metric('openstack.controller', value=1)


def test_legacy_cloud_still_uses_sdk_connection(fake_http, monkeypatch, mocker):
    monkeypatch.delenv('OS_CLIENT_CONFIG_FILE', raising=False)
    connect = mocker.patch('datadog_checks.openstack_controller.legacy.api.connection.Connection')
    sdk = connect.return_value
    sdk.list_networks.return_value = [{'id': 'fixture'}]
    instance = {
        'name': 'legacy',
        'openstack_cloud_name': 'monitoring',
        'openstack_config_file_path': '/fixture/clouds.yaml',
    }
    check = OpenStackControllerCheck('openstack_controller', {}, [instance])

    api = ApiFactory.create(check.log, instance, check.http)

    connect.assert_called_once_with(cloud='monitoring')
    sdk.authorize.assert_called_once_with()
    assert api.get_networks() == [{'id': 'fixture'}]
    assert fake_http.requests == []


def test_legacy_sdk_404_still_reports_nova_warning(dd_run_check, mocker, caplog):
    instance = {'name': 'legacy', 'keystone_server_url': ROOT, 'openstack_cloud_name': 'monitoring'}
    check = OpenStackControllerCheck('openstack_controller', {}, [instance])
    connect = mocker.patch('datadog_checks.openstack_controller.legacy.api.connection.Connection')
    sdk = connect.return_value
    sdk.get_service.return_value = {'id': 'fixture'}
    sdk.search_endpoints.return_value = [{'interface': 'public', 'links': {'self': NOVA}}]
    sdk.search_projects.side_effect = NotFoundException('SDK fixture error', response=FakeHTTPResponse(status_code=404))

    dd_run_check(check)

    assert 'Error reaching Nova API' in caplog.text
    assert 'applying exponential backoff' not in caplog.text
