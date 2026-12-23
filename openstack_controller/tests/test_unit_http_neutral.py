# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import logging

import pytest

from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.openstack_controller import OpenStackControllerCheck
from datadog_checks.openstack_controller.components.component import Component

pytestmark = pytest.mark.unit

KEYSTONE = 'http://127.0.0.1:8080/identity'


@pytest.mark.parametrize('file_config', [False, True], ids=['direct', 'clouds.yaml'])
def test_check_authenticates_through_neutral_client(fake_http, dd_run_check, aggregator, tmp_path, file_config: bool):
    instance = {
        'use_legacy_check_version': False,
        'components': {component.value: False for component in Component.Id},
    }
    if file_config:
        clouds = tmp_path / 'clouds.yaml'
        clouds.write_text(
            'clouds:\n'
            '  monitor:\n'
            '    auth:\n'
            f'      auth_url: {KEYSTONE}/v3/\n'
            '      username: probe\n'
            '      password: synthetic\n'
            '      user_domain_name: Default\n'
        )
        instance.update(openstack_cloud_name='monitor', openstack_config_file_path=str(clouds))
        expected_domain = {'name': 'Default'}
        expected_tag = f'keystone_server:{KEYSTONE}/v3/'
    else:
        instance.update(keystone_server_url=KEYSTONE, username='probe', password='synthetic', domain_id='default')
        expected_domain = {'id': 'default'}
        expected_tag = f'keystone_server:{KEYSTONE}'

    for token in ('unscoped', 'system', 'project'):
        fake_http.register_response(
            'POST',
            f'{KEYSTONE}/v3/auth/tokens',
            FakeHTTPResponse(
                status_code=201, headers={'X-Subject-Token': token}, json_result={'token': {'catalog': []}}
            ),
            once=True,
        )
    fake_http.register_response(
        'GET',
        f'{KEYSTONE}/v3/auth/projects',
        FakeHTTPResponse(json_result={'projects': [{'id': 'target', 'name': 'monitor', 'domain_id': 'default'}]}),
        once=True,
    )
    check = OpenStackControllerCheck('openstack_controller', {}, [instance])

    dd_run_check(check)

    fake_http.assert_all_responses_consumed()
    auth_payloads = [request.options['json']['auth'] for request in fake_http.requests if request.method == 'POST']
    assert [payload.get('scope') for payload in auth_payloads] == [
        None,
        {'system': {'all': True}},
        {'project': {'id': 'target'}},
    ]
    assert all(
        payload['identity']['password']['user'] == {'name': 'probe', 'password': 'synthetic', 'domain': expected_domain}
        for payload in auth_payloads
    )
    assert check.http.get_header('X-Auth-Token') == 'project'
    aggregator.assert_metric('openstack.controller', value=1, tags=[expected_tag])


def test_keystone_failure_uses_http_error_reporting(fake_http, dd_run_check, caplog):
    caplog.set_level(logging.DEBUG)
    fake_http.register_response('POST', f'{KEYSTONE}/v3/auth/tokens', FakeHTTPResponse(status_code=401), once=True)
    check = OpenStackControllerCheck(
        'openstack_controller',
        {},
        [{'use_legacy_check_version': False, 'keystone_server_url': KEYSTONE, 'username': 'probe', 'password': 'test'}],
    )

    dd_run_check(check)

    fake_http.assert_all_responses_consumed()
    assert 'Error while authorizing user' in caplog.text
    assert 'User successfully authorized' not in caplog.text
    assert any(
        record.levelno == logging.DEBUG and 'HTTPClientStatusError' in record.getMessage() for record in caplog.records
    )
