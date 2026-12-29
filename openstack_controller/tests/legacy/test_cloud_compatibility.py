# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from openstack.config import loader
from pytest_mock import MockerFixture
from requests import PreparedRequest, Response, Session

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.openstack_controller.legacy.openstack_controller_legacy import OpenStackControllerLegacyCheck

pytestmark = pytest.mark.unit

KEYSTONE = 'https://identity.example.test/v3'
NEUTRON = 'https://network.example.test/v2.0'
OTHER_REGION = 'https://other-region.example.test/v2.0'


@pytest.mark.parametrize('auth_method', ['password', 'application_credential'])
def test_named_cloud_authenticates_and_collects_both_network_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture, aggregator: AggregatorStub, auth_method: str
):
    ca_file = tmp_path / 'ca.pem'
    ca_file.touch()
    if auth_method == 'password':
        auth = {
            'username': 'monitor-user',
            'user_domain_name': 'Default',
            'project_id': 'monitor-project',
            'password': 'clouds-password',
        }
        secure_auth = {'password': 'fixture-password'}
        expected_identity = {
            'user': {'name': 'monitor-user', 'domain': {'name': 'Default'}, 'password': 'fixture-password'}
        }
    else:
        auth = {'application_credential_id': 'fixture-id', 'application_credential_secret': 'clouds-secret'}
        secure_auth = {'application_credential_secret': 'fixture-secret'}
        expected_identity = {'id': 'fixture-id', 'secret': 'fixture-secret'}

    monitor_cloud = {
        'auth_type': 'v3password' if auth_method == 'password' else 'v3applicationcredential',
        'auth': {'auth_url': KEYSTONE, **auth},
        'region_name': 'RegionTwo',
        'interface': 'internal',
        'cacert': str(ca_file),
    }
    decoy_cloud = {**monitor_cloud, 'auth': {'auth_url': 'https://other-identity.example.test/v3', **auth}}
    clouds = tmp_path / 'clouds.yaml'
    clouds.write_text(
        yaml.safe_dump({'clouds': {'decoy': decoy_cloud, 'monitor': monitor_cloud}}, sort_keys=False),
        encoding='utf-8',
    )
    secure = tmp_path / 'secure.yaml'
    secure.write_text(yaml.safe_dump({'clouds': {'monitor': {'auth': secure_auth}}}), encoding='utf-8')
    default_clouds = tmp_path / 'default-clouds.yaml'
    default_clouds.write_text('clouds: {}\n', encoding='utf-8')
    monkeypatch.setenv('OS_CLIENT_CONFIG_FILE', str(default_clouds))
    monkeypatch.setenv('OS_CLIENT_SECURE_FILE', str(secure))
    monkeypatch.setattr(loader, 'SECURE_FILES', [])
    monkeypatch.delenv('OS_CLOUD', raising=False)

    catalog = [
        {
            'type': 'network',
            'name': 'neutron',
            'id': 'neutron',
            'endpoints': [
                {'id': 'other-region', 'region': 'RegionOne', 'interface': 'internal', 'url': OTHER_REGION},
                {'id': 'other-interface', 'region': 'RegionTwo', 'interface': 'public', 'url': OTHER_REGION},
                {'id': 'selected', 'region': 'RegionTwo', 'interface': 'internal', 'url': NEUTRON},
            ],
        }
    ]
    network_queries: list[dict[str, list[str]]] = []
    auth_requests: list[dict[str, Any]] = []

    def send(_session: Session, request: PreparedRequest, **options: Any) -> Response:
        assert request.url is not None
        url = urlsplit(request.url)
        endpoint = f'{url.scheme}://{url.netloc}{url.path.rstrip("/")}'
        response = Response()
        response.request = request
        response.url = request.url
        response.status_code = 200
        response.headers['Content-Type'] = 'application/json'
        if request.method == 'POST' and endpoint == f'{KEYSTONE}/auth/tokens':
            assert options['verify'] == str(ca_file)
            auth_requests.append(json.loads(request.body)['auth'])
            response.status_code = 201
            response.headers['X-Subject-Token'] = 'fixture-scope'
            payload = {
                'token': {
                    'methods': [auth_method],
                    'expires_at': '2099-01-01T00:00:00Z',
                    'project': {'id': 'monitor-project'},
                    'catalog': catalog,
                }
            }
        elif request.method == 'GET' and endpoint in (NEUTRON, NEUTRON.removesuffix('/v2.0')):
            payload = {'versions': [{'id': 'v2.0', 'status': 'CURRENT', 'links': [{'rel': 'self', 'href': NEUTRON}]}]}
        elif request.method == 'GET' and endpoint == f'{NEUTRON}/networks':
            assert options['verify'] == str(ca_file)
            assert request.headers['X-Auth-Token'] == 'fixture-scope'
            query = parse_qs(url.query)
            network_queries.append(query)
            if 'marker' not in query:
                network_id = 'network-one'
                links = [{'rel': 'next', 'href': f'{NEUTRON}/networks?limit=1&marker=network-one'}]
            else:
                network_id = 'network-two'
                links = []
            payload = {'networks': [{'id': network_id, 'admin_state_up': True}], 'networks_links': links}
        else:
            pytest.fail(f'Unexpected OpenStack fixture request: {request.method} {endpoint}')
        response._content = json.dumps(payload).encode()
        return response

    mocker.patch.object(Session, 'send', autospec=True, side_effect=send)
    instance = {
        'name': 'monitoring-check',
        'openstack_cloud_name': 'monitor',
        'openstack_config_file_path': str(clouds),
    }
    check = OpenStackControllerLegacyCheck('openstack_controller', {}, [instance])

    # The preliminary URL lookup disables environment overrides; SDK authentication does not.
    with monkeypatch.context() as lookup:
        lookup.setattr(loader, 'SECURE_FILES', [str(secure)])
        keystone_url = check._get_keystone_server_url(instance)
    assert keystone_url == KEYSTONE

    check.init_api(instance, keystone_url, [])
    check.collect_networks_metrics([], [], [])

    expected_auth = {'identity': {'methods': [auth_method], auth_method: expected_identity}}
    if auth_method == 'password':
        expected_auth['scope'] = {'project': {'id': 'monitor-project'}}
    assert auth_requests == [expected_auth]
    assert network_queries == [{}, {'limit': ['1'], 'marker': ['network-one']}]
    for network_id in ('network-one', 'network-two'):
        aggregator.assert_service_check('openstack.neutron.network.up', tags=[f'network:{network_id}'], count=1)
