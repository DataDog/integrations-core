# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import logging
from collections.abc import Callable
from pathlib import Path

import pytest

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.base.utils.http_protocol import HTTPHeaders
from datadog_checks.openstack_controller import OpenStackControllerCheck
from datadog_checks.openstack_controller.components.component import Component

pytestmark = pytest.mark.unit

KEYSTONE = 'http://127.0.0.1:8080/identity'
GLANCE = 'http://127.0.0.1:9292/image'


@pytest.mark.parametrize('file_config', [False, True], ids=['direct', 'clouds.yaml'])
def test_check_authenticates_through_neutral_client(
    fake_http: FakeHTTPClient,
    dd_run_check: Callable[..., None],
    aggregator: AggregatorStub,
    tmp_path: Path,
    file_config: bool,
    record_http_get_headers: list[tuple[str, HTTPHeaders]],
):
    instance = {
        'use_legacy_check_version': False,
        'components': {
            component.value: {'members': False} if component == Component.Id.IMAGE else False
            for component in Component.Id
        },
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

    project_catalog = [{'type': 'image', 'endpoints': [{'interface': 'public', 'url': GLANCE}]}]
    for token in ('unscoped', 'system', 'project'):
        fake_http.register_response(
            'POST',
            f'{KEYSTONE}/v3/auth/tokens',
            FakeHTTPResponse(
                status_code=201,
                headers={'X-Subject-Token': token},
                json_result={'token': {'catalog': project_catalog if token == 'project' else []}},
            ),
            once=True,
        )
    fake_http.register_response(
        'GET',
        f'{KEYSTONE}/v3/auth/projects',
        FakeHTTPResponse(json_result={'projects': [{'id': 'target', 'name': 'monitor', 'domain_id': 'default'}]}),
        once=True,
    )
    fake_http.register_response('GET', GLANCE, FakeHTTPResponse(), once=True)
    fake_http.register_response(
        'GET',
        f'{GLANCE}/v2/images',
        FakeHTTPResponse(json_result={'images': [{'id': 'fixture', 'status': 'active'}]}),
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
    assert [(url, headers.get('X-Auth-Token')) for url, headers in record_http_get_headers] == [
        (f'{KEYSTONE}/v3/auth/projects', 'system'),
        (GLANCE, 'project'),
        (f'{GLANCE}/v2/images', 'project'),
    ]
    aggregator.assert_metric('openstack.controller', value=1, tags=[expected_tag])
    aggregator.assert_metric(
        'openstack.glance.image.count', value=1, tags=[expected_tag, 'image_id:fixture', 'status:active']
    )


@pytest.mark.parametrize('method', ['get', 'post'])
def test_http_fixture_applies_case_insensitive_header_precedence(
    request: pytest.FixtureRequest, fake_http: FakeHTTPClient, method: str
):
    http_mock = request.getfixturevalue(f'mock_http_{method}')
    fake_http.set_header('X-Auth-Token', 'client')
    fake_http.set_header('X-OpenStack-Nova-API-Version', '2.1')
    fake_http.set_header('X-Client-Header', 'preserved')

    getattr(fake_http, method)(
        'http://127.0.0.1:8774/compute/v2.1',
        headers={'x-auth-token': 'request', 'x-openstack-nova-api-version': '2.53'},
        extra_headers={'X-OpenStack-Nova-API-Version': '2.93'},
    )

    headers = http_mock.call_args.kwargs['headers']
    assert headers['X-Auth-Token'] == 'request'
    assert headers['X-OpenStack-Nova-API-Version'] == '2.93'
    assert headers['X-Client-Header'] == 'preserved'


def test_keystone_failure_uses_http_error_reporting(
    fake_http: FakeHTTPClient, dd_run_check: Callable[..., None], caplog: pytest.LogCaptureFixture
):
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
