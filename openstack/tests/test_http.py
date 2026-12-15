# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import os
import ssl
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path
from threading import Thread

import certifi
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.stubs.datadog_agent import DatadogAgentStub
from datadog_checks.openstack.openstack import KeystoneCatalog, OpenStackCheck, OpenStackProjectScope

from .common import EXAMPLE_AUTH_RESPONSE, MOCK_CONFIG


@contextmanager
def loopback_routes(tls: ssl.SSLContext | None = None) -> Iterator[tuple[dict[str, str], list[tuple[str, str]]]]:
    routes: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def handle(self) -> None:
            # Certificate recovery can connect and close without sending an HTTP request.
            with suppress(ConnectionResetError):
                super().handle()

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers['Content-Length']))
            self.respond(auth_response)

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
        urls = {name: f'http://127.0.0.1:{server.server_port}' for server, name in servers.items()}
        scheme = 'http'
        if tls is not None:
            origin.socket = tls.wrap_socket(origin.socket, server_side=True)
            scheme = 'https'
            urls['origin'] = f'https://127.0.0.1:{origin.server_port}'

        # The alternate loopback hostname lets the Agent bypass a service without bypassing Keystone.
        catalog = deepcopy(EXAMPLE_AUTH_RESPONSE)
        for service in catalog['token']['catalog']:
            for endpoint in service['endpoints']:
                endpoint['url'] = f"{scheme}://localhost:{origin.server_port}/{service['name']}"
        auth_response = json.dumps(catalog).encode()
        threads = [
            Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True) for server in servers
        ]
        for thread in threads:
            thread.start()
        try:
            yield urls, routes
        finally:
            for server in servers:
                server.shutdown()
            for thread in threads:
                thread.join()


@pytest.fixture(autouse=True)
def isolate_http_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        # urllib ignores HTTP_PROXY when REQUEST_METHOD is set (httpoxy mitigation).
        if name.lower().endswith('_proxy') or name in ('REQUEST_METHOD', 'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE'):
            monkeypatch.delenv(name, raising=False)
    # Override any platform proxy settings with a nonmatching environment bypass rule.
    monkeypatch.setenv('no_proxy', 'no-proxy-match.example.test')


@pytest.fixture
def http_routes() -> Iterator[tuple[dict[str, str], list[tuple[str, str]]]]:
    with loopback_routes() as routes:
        yield routes


@pytest.fixture
def https_origin(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'OpenStack loopback test')])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName('localhost'), x509.IPAddress(IPv4Address('127.0.0.1'))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    bundle = tmp_path / 'ca.pem'
    bundle.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file = tmp_path / 'key.pem'
    key_file.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(bundle, key_file)
    with loopback_routes(tls) as (urls, _):
        yield urls['origin'], bundle


@pytest.mark.parametrize(
    'agent_proxy, agent_no_proxy, use_agent_proxy, env_proxy, expected_route',
    [
        pytest.param(True, False, None, True, 'agent', id='agent-proxy-precedes-environment'),
        pytest.param(True, True, None, True, 'origin', id='agent-no-proxy-match'),
        pytest.param(False, False, None, True, 'env', id='environment-proxy-without-agent-proxy'),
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


def test_no_proxy_matches_each_new_service_request(
    http_routes: tuple[dict[str, str], list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    datadog_agent: DatadogAgentStub,
):
    urls, routes = http_routes
    monkeypatch.setitem(datadog_agent._config, 'proxy', {'http': urls['agent'], 'no_proxy': ['localhost']})
    instance = deepcopy(MOCK_CONFIG['instances'][0])
    check = OpenStackCheck('openstack', {'keystone_server_url': urls['origin']}, [instance])

    scope = check.ensure_auth_scope(instance)
    assert scope.auth_token == 'test-token'
    check._send_api_service_checks(scope, [])
    assert routes == [('agent', 'POST'), ('origin', 'GET'), ('origin', 'GET')]


@pytest.mark.parametrize(
    'env_var, trusted_ca',
    [
        pytest.param(None, False, id='no-env-ca'),
        pytest.param('REQUESTS_CA_BUNDLE', True, id='requests-ca'),
        pytest.param('CURL_CA_BUNDLE', True, id='curl-ca'),
        pytest.param('REQUESTS_CA_BUNDLE', False, id='unrelated-ca'),
    ],
)
@pytest.mark.parametrize(
    'ssl_config, auth_verifies, api_verifies',
    [
        pytest.param({}, False, True, id='defaults'),
        pytest.param({'ssl_verify': True}, True, True, id='verify-both'),
        pytest.param({'ssl_verify': False}, False, False, id='verify-neither'),
    ],
)
def test_openstack_tls_verification(
    https_origin: tuple[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    aggregator: AggregatorStub,
    env_var: str | None,
    trusted_ca: bool,
    ssl_config: dict[str, bool],
    auth_verifies: bool,
    api_verifies: bool,
):
    url, bundle = https_origin
    if env_var:
        monkeypatch.setenv(env_var, str(bundle) if trusted_ca else certifi.where())

    instance = deepcopy(MOCK_CONFIG['instances'][0])
    check = OpenStackCheck('openstack', {'keystone_server_url': url, **ssl_config}, [instance])

    scope = check.ensure_auth_scope(instance)
    auth_ok = not auth_verifies or trusted_ca
    assert (scope is not None) == auth_ok
    aggregator.assert_service_check(check.IDENTITY_API_SC, status=check.OK if auth_ok else check.CRITICAL)

    # Exercise the API path even if the authentication client rejected the certificate.
    if scope is None:
        scope = OpenStackProjectScope('test-token', instance['auth_scope'], KeystoneCatalog(url, url))
    check._send_api_service_checks(scope, [])
    api_ok = not api_verifies or trusted_ca
    aggregator.assert_service_check(check.COMPUTE_API_SC, status=check.OK if api_ok else check.CRITICAL)
    aggregator.assert_service_check(check.NETWORK_API_SC, status=check.OK if api_ok else check.CRITICAL)
