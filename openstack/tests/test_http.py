# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import os
from collections.abc import Iterator
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from datadog_checks.base.stubs.datadog_agent import DatadogAgentStub
from datadog_checks.openstack.openstack import OpenStackCheck

from .common import EXAMPLE_AUTH_RESPONSE, MOCK_CONFIG


@pytest.fixture
def http_routes() -> Iterator[tuple[dict[str, str], list[tuple[str, str]]]]:
    routes: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers['Content-Length']))
            self.respond(json.dumps(EXAMPLE_AUTH_RESPONSE).encode())

        def do_GET(self) -> None:
            self.respond(b'{"projects": []}')

        def respond(self, body: bytes) -> None:
            routes.append((servers[self.server], self.command))
            self.send_response(200)
            self.send_header('X-Subject-Token', 'test-token')
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with (
        ThreadingHTTPServer(('127.0.0.1', 0), Handler) as origin,
        ThreadingHTTPServer(('127.0.0.1', 0), Handler) as agent,
        ThreadingHTTPServer(('127.0.0.1', 0), Handler) as env,
    ):
        servers = {origin: 'origin', agent: 'agent', env: 'env'}
        threads = [
            Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True) for server in servers
        ]
        for thread in threads:
            thread.start()
        try:
            yield {name: f'http://127.0.0.1:{server.server_port}' for server, name in servers.items()}, routes
        finally:
            for server in servers:
                server.shutdown()
            for thread in threads:
                thread.join()


@pytest.mark.parametrize(
    'agent_proxy, agent_no_proxy, use_agent_proxy, env_proxy, expected_route',
    [
        pytest.param(True, False, None, True, 'agent', id='agent-proxy-precedes-environment'),
        pytest.param(True, True, None, True, 'origin', id='agent-no-proxy-match'),
        pytest.param(False, False, None, True, 'env', id='environment-proxy-on-first-request'),
        pytest.param(True, False, False, True, 'env', id='agent-opt-out-keeps-environment-proxy'),
        pytest.param(True, False, False, False, 'origin', id='agent-opt-out-without-environment-proxy'),
    ],
)
def test_openstack_wire_proxy_routes(
    http_routes: tuple[dict[str, str], list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    datadog_agent: DatadogAgentStub,
    agent_proxy: bool,
    agent_no_proxy: bool,
    use_agent_proxy: bool | None,
    env_proxy: bool,
    expected_route: str,
):
    urls, routes = http_routes
    for name in list(os.environ):
        if name.lower().endswith('_proxy') or name == 'REQUEST_METHOD':
            monkeypatch.delenv(name, raising=False)
    # Override any platform proxy settings with a nonmatching environment bypass rule.
    monkeypatch.setenv('no_proxy', 'no-proxy-match.example.test')
    if env_proxy:
        monkeypatch.setenv('HTTP_PROXY', urls['env'])

    if agent_proxy:
        proxy: dict[str, str | list[str]] = {'http': urls['agent']}
        if agent_no_proxy:
            proxy['no_proxy'] = ['127.0.0.1']
        monkeypatch.setitem(datadog_agent._config, 'proxy', proxy)

    init_config: dict[str, str | bool] = {'keystone_server_url': urls['origin']}
    if use_agent_proxy is not None:
        init_config['use_agent_proxy'] = use_agent_proxy
    instance = deepcopy(MOCK_CONFIG['instances'][0])
    check = OpenStackCheck('openstack', init_config, [instance])

    scope = check.ensure_auth_scope(instance)
    assert scope.auth_token == 'test-token'
    assert check.get_all_projects(scope) == []
    assert routes == [(expected_route, 'POST'), (expected_route, 'GET')]


@pytest.mark.parametrize(
    'ssl_config, auth_verify, api_verify',
    [
        pytest.param({}, False, True, id='defaults'),
        pytest.param({'ssl_verify': True}, True, True, id='verify-both'),
        pytest.param({'ssl_verify': False}, False, False, id='verify-neither'),
    ],
)
def test_openstack_tls_client_defaults(ssl_config: dict[str, bool], auth_verify: bool, api_verify: bool):
    check = OpenStackCheck(
        'openstack', {'keystone_server_url': 'https://keystone.example.test', **ssl_config}, MOCK_CONFIG['instances']
    )
    assert check._auth_http.tls_config['tls_verify'] is auth_verify
    assert check._api_http.tls_config['tls_verify'] is api_verify


@pytest.mark.parametrize('env_var', ['REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE'])
@pytest.mark.parametrize(
    'ssl_config, auth_verify, api_verify',
    [
        pytest.param({}, False, '/env/ca.pem', id='defaults'),
        pytest.param({'ssl_verify': True}, '/env/ca.pem', '/env/ca.pem', id='verify-both'),
        pytest.param({'ssl_verify': False}, False, False, id='verify-neither'),
    ],
)
def test_openstack_env_ca_bundle_applies_to_verified_clients(
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
    ssl_config: dict[str, bool],
    auth_verify: bool | str,
    api_verify: bool | str,
):
    for name in ('REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(env_var, '/env/ca.pem')

    check = OpenStackCheck(
        'openstack', {'keystone_server_url': 'https://keystone.example.test', **ssl_config}, MOCK_CONFIG['instances']
    )

    assert check._auth_http.options['verify'] == auth_verify
    assert check._api_http.options['verify'] == api_verify
