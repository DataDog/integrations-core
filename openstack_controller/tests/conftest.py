# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import json
import os
import re
from collections.abc import Callable, Iterator, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any, Unpack
from urllib.parse import urlparse

import mock
import pytest
import yaml
from pytest_mock import MockerFixture

import tests.configs as configs
from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.base.utils.http_protocol import HTTPHeaders, HTTPRequestOptions, HTTPResponse
from datadog_checks.dev import docker_run
from datadog_checks.dev.conditions import CheckDockerLogs
from datadog_checks.dev.fs import get_here
from datadog_checks.dev.ssh_tunnel import socks_proxy as legacy_socks_proxy
from datadog_checks.dev.terraform import terraform_run as legacy_terraform_run
from datadog_checks.openstack_controller import OpenStackControllerCheck
from tests.legacy.common import USE_OPENSTACK_SANDBOX

from .endpoints import IRONIC_ENDPOINTS, NOVA_ENDPOINTS
from .ssh_tunnel import socks_proxy
from .terraform import terraform_run

USE_OPENSTACK_GCP = os.environ.get('USE_OPENSTACK_GCP')


def _legacy_environment() -> Iterator[dict[str, Any] | tuple[dict[str, Any], dict[str, Any]]]:
    if USE_OPENSTACK_SANDBOX:
        with legacy_terraform_run(os.path.join(get_here(), 'legacy', 'terraform')) as outputs:
            ip = outputs['ip']['value']
            internal_ip = outputs['internal_ip']['value']
            private_key = outputs['ssh_private_key']['value']
            instance = {
                'name': 'test',
                'keystone_server_url': 'http://{}/identity/v3'.format(internal_ip),
                'user': {'name': 'admin', 'password': 'labstack', 'domain': {'id': 'default'}},
                'ssl_verify': False,
            }
            with legacy_socks_proxy(ip, 'ubuntu', private_key) as socks:
                print("socks: %s", socks)
                socks_ip, socks_port = socks
                agent_config = {'proxy': {'http': 'socks5://{}:{}'.format(socks_ip, socks_port)}}
                yield instance, agent_config
    else:
        compose_file = os.path.join(get_here(), 'legacy', 'docker', 'docker-compose.yaml')
        conditions = [
            CheckDockerLogs(identifier='openstack-keystone', patterns=['server running']),
            CheckDockerLogs(identifier='openstack-nova', patterns=['server running']),
            CheckDockerLogs(identifier='openstack-neutron', patterns=['server running']),
            CheckDockerLogs(identifier='openstack-ironic', patterns=['server running']),
        ]
        with docker_run(compose_file, conditions=conditions):
            instance = {
                'name': 'test',
                'keystone_server_url': 'http://127.0.0.1:8080/identity/v3',
                'user': {'name': 'admin', 'password': 'labstack', 'domain': {'id': 'default'}},
                'ssl_verify': False,
            }
            yield instance


@pytest.fixture(scope='session')
def dd_environment():
    # The setup runner resolves this fixture from the first runnable test, which may be a unit test.
    if os.environ.get('OPENSTACK_E2E_LEGACY') == 'true':
        yield from _legacy_environment()
    elif USE_OPENSTACK_GCP:

        def replace_env_vars(match):
            # Extract variable name from the matched string
            var_name = match.group(1)
            # Return the environment variable value or the original string if not found
            return os.environ.get(var_name, match.group(0))

        # Read the YAML file
        with open(configs.TEST_OPENSTACK_CONFIG_E2E_PATH, 'r') as file:
            content = file.read()
            # Replace environment variable placeholders
            content = re.sub(r'\$\{([^}]+)\}', replace_env_vars, content)
        # Parse the YAML with substituted values
        data = yaml.safe_load(content)
        # Write the modified content back to a file:
        with open(configs.TEST_OPENSTACK_UPDATED_CONFIG_E2E_PATH, 'w') as file:
            yaml.dump(data, file)

        with terraform_run(os.path.join(get_here(), 'terraform')) as outputs:
            ip = outputs['ip']['value']
            internal_ip = outputs['internal_ip']['value']
            private_key = outputs['ssh_private_key']['value']
            instance = {
                'keystone_server_url': 'http://{}/identity'.format(internal_ip),
                'username': 'admin',
                'password': 'password',
                'ssl_verify': False,
                'nova_microversion': '2.93',
                'ironic_microversion': '1.80',
                '#openstack_cloud_name': 'test_cloud',
                '#openstack_config_file_path': '/home/openstack_controller/tests/config/openstack_config_updated.yaml',
                'endpoint_region_id': 'RegionOne',
                'use_legacy_check_version': False,
            }
            env = dict(os.environ)
            with socks_proxy(
                ip,
                re.sub('([.@])', '_', env['TF_VAR_user']).lower(),
                private_key,
            ) as socks:
                socks_ip, socks_port = socks
                agent_config = {'proxy': {'http': 'socks5://{}:{}'.format(socks_ip, socks_port)}}
                yield instance, agent_config
    else:
        compose_file = os.path.join(get_here(), 'docker', 'docker-compose.yaml')
        conditions = [
            CheckDockerLogs(identifier='openstack-keystone', patterns=['server running']),
            CheckDockerLogs(identifier='openstack-nova', patterns=['server running']),
            CheckDockerLogs(identifier='openstack-cinder', patterns=['server running']),
            CheckDockerLogs(identifier='openstack-neutron', patterns=['server running']),
            CheckDockerLogs(identifier='openstack-ironic', patterns=['server running']),
            CheckDockerLogs(identifier='openstack-octavia', patterns=['server running']),
        ]
        with docker_run(compose_file, conditions=conditions):
            instance = {
                'keystone_server_url': 'http://127.0.0.1:8080/identity',
                'username': 'admin',
                'password': 'password',
                'ssl_verify': False,
                'use_legacy_check_version': False,
            }
            yield instance


@pytest.fixture
def openstack_controller_check():
    return lambda instance: OpenStackControllerCheck('openstack', {}, [instance])


@pytest.fixture
def check(instance):
    return OpenStackControllerCheck('openstack', {}, [instance])


def get_json_value_from_file(file_path):
    with open(file_path, 'r') as file:
        return json.load(file)


@pytest.fixture
def mock_responses():
    responses_map = {}

    def process_files(dir, response_parent):
        for file in dir.rglob('*'):
            if file.is_file() and file.stem != ".slash":
                relative_dir_path = (
                    "/" + str(file.parent.relative_to(dir)) + ("/" if (file.parent / ".slash").is_file() else "")
                )
                if relative_dir_path not in response_parent:
                    response_parent[relative_dir_path] = {}
                json_data = get_json_value_from_file(file)
                response_parent[relative_dir_path][file.stem] = json_data

    def process_dir(dir, response_parent):
        response_parent[dir.name] = {}
        process_files(dir, response_parent[dir.name])

    def create_responses_tree():
        root_dir_path = os.path.join(get_here(), 'fixtures')
        method_subdirs = [d for d in Path(root_dir_path).iterdir() if d.is_dir() and d.name in ['GET', 'POST']]
        for method_subdir in method_subdirs:
            process_dir(method_subdir, responses_map)
        nova_subdirs = [d for d in Path(root_dir_path).iterdir() if d.is_dir() and d.name.startswith('nova')]
        for nova_subdir in nova_subdirs:
            process_dir(nova_subdir, responses_map)
        ironic_subdirs = [d for d in Path(root_dir_path).iterdir() if d.is_dir() and d.name.startswith('ironic')]
        for ironic_subdir in ironic_subdirs:
            process_dir(ironic_subdir, responses_map)

    def method(method, url, file='response', headers=None, params=None):
        filename = file
        request_path = url
        request_path = request_path.replace('?', '/')
        if params:
            param_string = '/'.join('{}={}'.format(key, str(val)) for key, val in params.items())
            request_path = '{}/{}'.format(url, param_string)
        if any(re.search(pattern, request_path) for pattern in NOVA_ENDPOINTS):
            microversion = headers.get('X-OpenStack-Nova-API-Version') if headers else None
            filename = f'{file}-{microversion}' if microversion else file
        if any(re.search(pattern, request_path) for pattern in IRONIC_ENDPOINTS):
            microversion = headers.get('X-OpenStack-Ironic-API-Version') if headers else None
            filename = f'{file}-{microversion}' if microversion else file

        response = responses_map.get(method, {}).get(request_path, {}).get(filename)
        return response

    create_responses_tree()
    yield method


def get_url_path(url):
    parsed_url = urlparse(url)
    return parsed_url.path + "?" + parsed_url.query if parsed_url.query else parsed_url.path


def _snapshot_http_headers(
    client: FakeHTTPClient, headers: Mapping[str, str] | None, extra_headers: Mapping[str, str] | None
) -> HTTPHeaders:
    # Normalize before merging: an override can use different casing from the client default.
    sources = (client.options['headers'], headers, extra_headers)
    return HTTPHeaders({name.lower(): value for source in sources if source for name, value in source.items()})


@pytest.fixture
def record_http_get_headers(mocker: MockerFixture) -> list[tuple[str, HTTPHeaders]]:
    recorded: list[tuple[str, HTTPHeaders]] = []
    get = FakeHTTPClient.get

    def record(client: FakeHTTPClient, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        recorded.append((url, _snapshot_http_headers(client, options.get('headers'), options.get('extra_headers'))))
        return get(client, url, **options)

    mocker.patch.object(FakeHTTPClient, 'get', autospec=True, side_effect=record)
    return recorded


@pytest.fixture
def mock_http_get(
    request: pytest.FixtureRequest, fake_http: FakeHTTPClient, mocker: MockerFixture, mock_responses: Callable[..., Any]
) -> mock.MagicMock:
    param = getattr(request, 'param', None) or {}
    http_error = param.get('http_error', {})
    data = param.get('mock_data', {})
    elapsed_total_seconds = param.get('elapsed_total_seconds', {})

    def get(
        url: str, *, headers: Mapping[str, str], params: Mapping[str, Any] | None = None, **options: Any
    ) -> HTTPResponse:
        path = get_url_path(url)
        if path in http_error:
            return http_error[path]
        if path in data:
            return FakeHTTPResponse(json_result=data[path])
        result = mock_responses('GET', path, headers=headers, params=params)
        if result is None:
            return FakeHTTPResponse(status_code=404, url=url)
        return FakeHTTPResponse(json_result=result, elapsed=timedelta(seconds=elapsed_total_seconds.get(path, 0)))

    mock_get = mock.MagicMock(side_effect=get)

    def answer(
        client: FakeHTTPClient,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        **options: Any,
    ) -> HTTPResponse:
        # Snapshot pagination parameters before the next page changes them.
        if params is not None:
            options['params'] = dict(params)
        return mock_get(url, headers=_snapshot_http_headers(client, headers, extra_headers), **options)

    mocker.patch.object(FakeHTTPClient, 'get', autospec=True, side_effect=answer)
    return mock_get


@pytest.fixture
def mock_http_post(
    request: pytest.FixtureRequest, fake_http: FakeHTTPClient, mocker: MockerFixture, mock_responses: Callable[..., Any]
) -> mock.MagicMock:
    param = getattr(request, 'param', None) or {}
    replace = param.get('replace', {})
    http_error = param.get('http_error', {})

    def post(url: str, **options: Any) -> HTTPResponse:
        path = get_url_path(url)
        if path in http_error:
            return http_error[path]
        headers = {}
        if path == '/identity/v3/auth/tokens':
            file = options['json'].get('auth', {}).get('scope', 'unscoped')
            if isinstance(file, dict):
                file = 'system' if 'system' in file else file.get('project', {}).get('id')
            result = mock_responses('POST', path, file)
            headers = {'X-Subject-Token': f'token_{file}'}
        else:
            result = mock_responses('POST', path)
        if result is None:
            return FakeHTTPResponse(status_code=404, url=url)
        if path in replace:
            result = replace[path](result)
        return FakeHTTPResponse(json_result=result, headers=headers)

    mock_post = mock.MagicMock(side_effect=post)

    def answer(
        client: FakeHTTPClient,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        **options: Any,
    ) -> HTTPResponse:
        return mock_post(url, headers=_snapshot_http_headers(client, headers, extra_headers), **options)

    mocker.patch.object(FakeHTTPClient, 'post', autospec=True, side_effect=answer)
    return mock_post
