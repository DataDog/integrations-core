# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import gzip
import json
import logging
import socket
import ssl
import sys
import traceback
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
from pathlib import Path
from socketserver import StreamRequestHandler, TCPServer
from threading import Event, Thread

import pytest
import requests
from pytest_mock import MockerFixture
from urllib3 import util as urllib3_util

from datadog_checks.base import AgentCheck
from datadog_checks.base.checks.openmetrics.v2.scraper.base_scraper import OpenMetricsScraper
from datadog_checks.base.errors import ConfigurationError
from datadog_checks.base.log import AgentLogHandler
from datadog_checks.base.stubs.datadog_agent import DatadogAgentStub
from datadog_checks.base.utils.http import create_http_client
from datadog_checks.base.utils.http_exceptions import (
    HTTPClientConnectionError,
    HTTPClientInvalidURLError,
    HTTPClientLineTooLongError,
    HTTPClientReadTimeoutError,
    HTTPClientRequestError,
    HTTPClientSSLError,
    HTTPClientStatusError,
)
from datadog_checks.base.utils.http_protocol import HTTPClient
from datadog_checks.dev.utils import ON_WINDOWS

from .common import FIXTURE_PATH, run_server

pytestmark = pytest.mark.unit

RESPONSE_COOKIE = 'session=synthetic-cookie'
RESPONSE_CREDENTIAL = 'synthetic-credential'
GZIP_MEMBERS = (b'first\n' * 12_000, b'second\n')


class NeutralCheck(AgentCheck):
    AGNOSTIC_HTTP_CLIENT = True


class ContractHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    release_body: Event

    def do_GET(self) -> None:
        if self.path == '/redirect':
            self.respond(302, Location='/final', **{'Set-Cookie': 'redirected=1; Path=/'})
        elif self.path == '/response-headers':
            self.respond(200, **{'Set-Cookie': RESPONSE_COOKIE, 'X-Integration-Credential': RESPONSE_CREDENTIAL})
        elif self.path == '/missing':
            self.respond(404, b'not found')
        elif self.path == '/stream':
            self.respond(200, 'café\nsecond\nlast'.encode(), **{'Content-Type': 'text/plain; charset=utf-8'})
        elif self.path in ('/gzip', '/stacked-gzip'):
            content = b''.join(map(gzip.compress, GZIP_MEMBERS))
            content_encoding = 'gzip'
            if self.path == '/stacked-gzip':
                content = gzip.compress(content)
                content_encoding = 'gzip, gzip'
            self.respond(200, content, **{'Content-Encoding': content_encoding})
        elif self.path == '/stall':
            self.send_response(200)
            self.send_header('Content-Length', '1')
            self.end_headers()
            self.release_body.wait(5)
        elif self.path == '/digest' and not self.headers.get('Authorization', '').startswith('Digest '):
            challenge = 'Digest realm="contract", nonce="abcdef", qop="auth", algorithm=MD5'
            self.respond(401, **{'WWW-Authenticate': challenge})
        elif self.path.startswith('http://'):
            self.respond(200, self.path.encode())
        else:
            self.respond(200, json.dumps(dict(self.headers.items())).encode(), **{'Content-Type': 'application/json'})

    def do_POST(self) -> None:
        if self.headers.get('Transfer-Encoding') == 'chunked':
            assert 'Content-Length' not in self.headers
            chunks = []
            while size := int(self.rfile.readline(), 16):
                chunks.append(self.rfile.read(size))
                assert self.rfile.read(2) == b'\r\n'
            assert self.rfile.read(2) == b'\r\n'
            body = b''.join(chunks)
        else:
            body = self.rfile.read(int(self.headers['Content-Length']))
        if self.path == '/redirect-post':
            self.respond(307, Location='/echo')
        elif self.path == '/token':
            self.respond(200, b'{"access_token":"test-token"}', **{'Content-Type': 'application/json'})
        elif self.path == '/dcos/token':
            self.respond(200, b'{"token":"test-dcos-token"}', **{'Content-Type': 'application/json'})
        else:
            self.respond(201, body, **{'Content-Type': self.headers['Content-Type']})

    def respond(self, status: int, body: bytes = b'', **headers: str) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def endpoint() -> Iterator[str]:
    class Handler(ContractHandler):
        release_body = Event()

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            Handler.release_body.set()
            server.shutdown()
            thread.join()


@pytest.fixture(params=['requests', 'httpx2'])
def client(request: pytest.FixtureRequest) -> Iterator[HTTPClient]:
    check = NeutralCheck('test', {}, [{'http_backend': request.param, 'skip_proxy': True}])
    try:
        yield check.http
    finally:
        check.http.close()


def test_httpx2_response_headers_stay_out_of_agent_logs(
    endpoint: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, mocker: MockerFixture
):
    agent_log = mocker.patch('datadog_checks.base.log.datadog_agent.log')
    handler = AgentLogHandler()
    handled = mocker.spy(handler, 'handle')
    library_logger = logging.getLogger('httpcore2')
    transport_logger = logging.getLogger('httpcore2.http11')
    integration_logger = logging.getLogger('httpcore2_example')
    for logger in (library_logger, transport_logger, integration_logger):
        caplog.set_level(logging.DEBUG, logger=logger.name)
        monkeypatch.setattr(logger, 'handlers', [handler])
        monkeypatch.setattr(logger, 'propagate', False)

    check = NeutralCheck('test', {}, [{'http_backend': 'httpx2', 'skip_proxy': True}])
    try:
        response = check.http.get(f'{endpoint}/response-headers')
    finally:
        check.http.close()

    if response.headers.get('Set-Cookie') != RESPONSE_COOKIE:
        pytest.fail('The response lost its Set-Cookie header', pytrace=False)
    if response.headers.get('X-Integration-Credential') != RESPONSE_CREDENTIAL:
        pytest.fail('The response lost its custom credential header', pytrace=False)
    assert any(
        record.name == transport_logger.name
        and record.levelno == logging.DEBUG
        and RESPONSE_CREDENTIAL in record.getMessage()
        for record in (call.args[0] for call in handled.call_args_list)
    )

    library_logger.warning('httpcore2 parent record')
    integration_logger.debug('unrelated integration diagnostic')
    if any(
        value in call.args[0] for call in agent_log.call_args_list for value in (RESPONSE_COOKIE, RESPONSE_CREDENTIAL)
    ):
        pytest.fail('The Agent received a raw transport response header', pytrace=False)
    assert not any('httpcore2 parent record' in call.args[0] for call in agent_log.call_args_list)
    assert any(
        message.endswith('unrelated integration diagnostic') and level == logging.DEBUG
        for message, level in (call.args for call in agent_log.call_args_list)
    )


@pytest.fixture
def forbid_requests_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_requests_transport(*args: object, **kwargs: object) -> None:
        pytest.fail('This request selected httpx2 but used the Requests transport')

    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', fail_requests_transport)


@pytest.mark.usefixtures('forbid_requests_transport')
def test_selected_backend_is_used_by_secondary_client(endpoint: str):
    # Creating clients with separate scraper settings must not drop the check's backend selection.
    check = NeutralCheck('test', {'http_backend': 'httpx2'}, [{}])
    client = check.create_http_client(instance={'skip_proxy': True}, init_config={})
    try:
        assert client.get(endpoint).status_code == 200
    finally:
        client.close()


@pytest.mark.parametrize('instance', [{'http_backend': 'requests'}, {}], ids=['instance-over-init', 'unset'])
def test_neutral_requests_path_needs_no_httpx2(
    endpoint: str, monkeypatch: pytest.MonkeyPatch, instance: dict[str, str]
):
    monkeypatch.delitem(sys.modules, 'datadog_checks.base.utils.httpx2_adapter', raising=False)
    monkeypatch.setitem(sys.modules, 'httpx2', None)
    init_config = {'http_backend': 'httpx2'} if instance else {}
    check = NeutralCheck('test', init_config, [{'skip_proxy': True, **instance}])
    try:
        response = check.http.get(f'{endpoint}/missing')
        with pytest.raises(HTTPClientStatusError):
            response.raise_for_status()
    finally:
        check.http.close()


def test_missing_selected_backend_fails_instead_of_falling_back(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delitem(sys.modules, 'datadog_checks.base.utils.httpx2_adapter', raising=False)
    monkeypatch.setitem(sys.modules, 'httpx2', None)
    check = NeutralCheck('test', {}, [{'http_backend': 'httpx2'}])

    with pytest.raises(ConfigurationError, match='httpx2'):
        check.create_http_client()


def test_unknown_backend_fails_instead_of_falling_back():
    check = NeutralCheck('test', {}, [{'http_backend': 'unknown'}])

    with pytest.raises(ConfigurationError, match='http_backend'):
        check.create_http_client()


def test_httpx2_rejects_certificate_pinning_at_selection(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(sys.modules, 'datadog_checks.base.utils.httpx2_adapter', None)
    fingerprint = 'a' * 40

    with pytest.raises(ConfigurationError, match='httpx2.*tls_server_fingerprint.*Requests') as exc:
        create_http_client({}, {}, agnostic=True, backend='httpx2', tls_server_fingerprint=fingerprint)

    assert fingerprint not in str(exc.value)


@pytest.fixture(params=[(True, False), (False, True)], ids=['configured', 'injection-still-active'])
def boringssl_mode(
    request: pytest.FixtureRequest, datadog_agent: DatadogAgentStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured, injected = request.param
    monkeypatch.setitem(datadog_agent._config, 'use_boringssl', configured)
    monkeypatch.setattr(urllib3_util, 'IS_PYOPENSSL', injected)
    monkeypatch.setitem(sys.modules, 'datadog_checks.base.utils.httpx2_adapter', None)


@pytest.mark.usefixtures('boringssl_mode')
def test_httpx2_selection_is_rejected_in_boringssl_mode():
    check = NeutralCheck('test', {'http_backend': 'httpx2'}, [{}])

    with pytest.raises(ConfigurationError, match='httpx2.*use_boringssl.*Requests'):
        _ = check.http
    with pytest.raises(ConfigurationError, match='httpx2.*use_boringssl.*Requests'):
        check.create_http_client(instance={}, init_config={})
    with pytest.raises(ConfigurationError, match='httpx2.*use_boringssl.*Requests'):
        create_http_client({}, {}, agnostic=True, backend='httpx2')


@pytest.mark.usefixtures('boringssl_mode')
def test_requests_selection_remains_available_in_boringssl_mode():
    NeutralCheck('test', {}, [{}]).http.close()
    NeutralCheck('test', {'http_backend': 'httpx2'}, [{'http_backend': 'requests'}]).http.close()
    AgentCheck('test', {}, [{'http_backend': 'httpx2'}]).http.close()
    create_http_client({}, {}, agnostic=True).close()
    create_http_client({}, {}, agnostic=True, backend='requests').close()


def test_legacy_contract_remains_requests(endpoint: str):
    check = AgentCheck('test', {}, [{'skip_proxy': True, 'http_backend': 'httpx2'}])
    try:
        response = check.http.get(f'{endpoint}/missing')
        assert isinstance(response, requests.Response)
        with pytest.raises(requests.HTTPError) as exc:
            response.raise_for_status()
        assert not isinstance(exc.value, HTTPClientStatusError)
    finally:
        check.http.close()


@pytest.mark.parametrize(
    ('check_cls', 'instance', 'init_config', 'expected'),
    [
        (AgentCheck, {}, {}, False),
        (AgentCheck, {'http_backend': 'synthetic-value'}, {}, True),
        (AgentCheck, {}, {'http_backend': None}, True),
        (AgentCheck, {'http_backend': 'synthetic-value'}, {'http_backend': None}, True),
        (NeutralCheck, {'http_backend': 'httpx2'}, {}, False),
    ],
    ids=['legacy-unset', 'legacy-instance', 'legacy-init', 'legacy-both', 'neutral'],
)
def test_only_legacy_checks_log_an_explicit_backend_setting(
    check_cls: type[AgentCheck],
    instance: dict[str, object],
    init_config: dict[str, object],
    expected: bool,
    caplog: pytest.LogCaptureFixture,
):
    caplog.set_level(logging.DEBUG)
    check = check_cls('test', init_config, [instance])
    check.create_http_client().close()

    diagnostics = [record for record in caplog.records if 'http_backend' in record.getMessage()]
    assert bool(diagnostics) is expected
    assert all(record.levelno == logging.DEBUG for record in diagnostics)
    assert 'synthetic-value' not in caplog.text


def test_json_round_trip(client: HTTPClient, endpoint: str):
    response = client.post(endpoint, json={'metric': 7})

    assert response.status_code == 201
    assert response.headers['content-type'] == 'application/json'
    assert response.json() == {'metric': 7}


@pytest.mark.parametrize('body_kind', ['bytearray', 'binary-reader', 'text-reader'])
def test_request_body_round_trip(client: HTTPClient, endpoint: str, body_kind: str):
    payload = b'ordinary upload' if body_kind == 'text-reader' else b'\x00\xffbinary upload'
    if body_kind == 'text-reader':
        body = StringIO(payload.decode())
    elif body_kind == 'binary-reader':
        body = BytesIO(payload)
    else:
        body = bytearray(payload)
    response = client.post(endpoint, data=body, extra_headers={'Content-Type': 'application/octet-stream'}, timeout=3)

    assert response.status_code == 201
    assert response.content == payload


@pytest.mark.usefixtures('forbid_requests_transport')
def test_httpx2_streams_utf8_text_body_through_redirect(endpoint: str):
    class BoundedTextReader(StringIO):
        def read(self, size: int = -1) -> str:
            assert 0 < size <= 65536
            return super().read(size)

    text = 'café\n' * 20_000
    prefix = 'skip:'
    body = BoundedTextReader(prefix + text)
    body.seek(len(prefix))
    client = create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2')
    try:
        response = client.post(
            f'{endpoint}/redirect-post', data=body, extra_headers={'Content-Type': 'text/plain'}, timeout=3
        )
        assert [hop.status_code for hop in response.history] == [307]
        assert response.content == text.encode()
    finally:
        client.close()


def test_redirect_preserves_history_and_persistent_cookie(client: HTTPClient, endpoint: str):
    client.set_header('X-Default', 'configured')
    response = client.get(f'{endpoint}/redirect', extra_headers={'X-Default': 'override'}, persist=True)

    assert response.url == f'{endpoint}/final'
    assert [hop.status_code for hop in response.history] == [302]
    assert response.json()['X-Default'] == 'override'
    assert client.cookies.get('redirected') == '1'
    assert client.get(f'{endpoint}/final', persist=True).json()['Cookie'] == 'redirected=1'
    assert 'Cookie' not in client.get(f'{endpoint}/final', persist=False).json()


def test_stream_decodes_split_utf8(client: HTTPClient, endpoint: str):
    with client.get(f'{endpoint}/stream', stream=True) as response:
        assert list(response.iter_lines(chunk_size=2, decode_unicode=True)) == ['café', 'second', 'last']


@pytest.mark.parametrize('path', ['/gzip', '/stacked-gzip'])
def test_stream_decodes_all_gzip_members(client: HTTPClient, endpoint: str, path: str):
    with client.get(f'{endpoint}{path}', stream=True) as response:
        chunks = list(response.iter_content(chunk_size=8192))
        assert all(0 < len(chunk) <= 8192 for chunk in chunks)
        assert b''.join(chunks) == b''.join(GZIP_MEMBERS)


def test_stream_enforces_line_limit(client: HTTPClient, endpoint: str):
    client.max_line_size = 5
    with client.get(f'{endpoint}/stream', stream=True) as response:
        with pytest.raises(HTTPClientLineTooLongError):
            list(response.iter_lines())


def test_status_error_exposes_neutral_request_and_response(client: HTTPClient, endpoint: str):
    url = f'{endpoint}/missing'
    response = client.get(url)

    with pytest.raises(HTTPClientStatusError) as exc:
        response.raise_for_status()
    assert exc.value.response is response
    assert exc.value.request.method == 'GET'
    assert exc.value.request.url == url


def test_invalid_url_raises_neutral_request_error(client: HTTPClient):
    with pytest.raises(HTTPClientInvalidURLError):
        client.get('no-scheme.test')


def test_reads_translate_timeout_after_response_headers(client: HTTPClient, endpoint: str):
    with client.get(f'{endpoint}/stall', stream=True, timeout=(1, 0.2)) as response:
        assert response.status_code == 200
        with pytest.raises(HTTPClientReadTimeoutError):
            next(response.iter_content(1))


def test_openmetrics_does_not_ignore_body_read_failure(mocker: MockerFixture):
    import httpx2

    class FailedBody(httpx2.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield b'fixture_metric 1\n'
            raise httpx2.ReadError('synthetic body read failure')

    def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={'Content-Type': 'text/plain'}, stream=FailedBody(), request=request)

    mocker.patch('httpx2.HTTPTransport.handle_request', side_effect=respond)
    client = create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2')
    try:
        scraper = OpenMetricsScraper.__new__(OpenMetricsScraper)
        scraper.endpoint = 'http://example.invalid/metrics'
        scraper.ignore_connection_errors = True
        scraper.log = logging.getLogger(__name__)
        mocker.patch.object(scraper, 'get_connection', side_effect=lambda: client.get(scraper.endpoint, stream=True))

        lines = scraper.stream_connection_lines()
        assert next(lines) == 'fixture_metric 1'
        with pytest.raises(HTTPClientRequestError):
            next(lines)
    finally:
        client.close()


@pytest.mark.parametrize('phase', ['send', 'stream'])
@pytest.mark.parametrize(
    ('error_name', 'expected_error'),
    [('LocalProtocolError', HTTPClientRequestError), ('RemoteProtocolError', HTTPClientConnectionError)],
    ids=['local', 'remote'],
)
@pytest.mark.usefixtures('forbid_requests_transport')
def test_httpx2_protocol_error_has_safe_diagnostics(
    phase: str,
    error_name: str,
    expected_error: type[HTTPClientRequestError],
    caplog: pytest.LogCaptureFixture,
    mocker: MockerFixture,
):
    import httpx2

    marker = 'synthetic-protocol-marker'
    error = getattr(httpx2, error_name)

    class FailingStream(httpx2.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            raise error(marker)

    def respond(request: httpx2.Request) -> httpx2.Response:
        if phase == 'send':
            raise error(marker)
        return httpx2.Response(200, stream=FailingStream(), request=request)

    mocker.patch('httpx2.HTTPTransport.handle_request', side_effect=respond)
    mocker.patch('datadog_checks.base.utils.http.create_auth_token_handler')
    logger = logging.getLogger(f'{__name__}.protocol_diagnostics')
    caplog.set_level(logging.DEBUG, logger=logger.name)
    client = create_http_client(
        {'auth_token': {'reader': 'synthetic'}}, {}, logger=logger, agnostic=True, backend='httpx2'
    )
    try:
        # Consumers can ignore connection failures without suppressing a failed body read.
        error_type = HTTPClientRequestError if phase == 'stream' else expected_error
        with pytest.raises(error_type) as exc:
            with client.get('http://origin.test/', stream=True) as response:
                next(response.iter_content(1))
        if phase == 'stream':
            assert not isinstance(exc.value, HTTPClientConnectionError)
        messages = [record.getMessage() for record in caplog.records if record.name == logger.name]
        if phase == 'send':
            assert any('Renewing auth token' in text for text in messages)
        assert marker not in str(exc.value)
        assert marker not in ''.join(traceback.format_exception(exc.value))
        assert all(marker not in text for text in messages)
    finally:
        client.close()


@pytest.mark.usefixtures('forbid_requests_transport')
def test_httpx2_remote_protocol_error_during_proxy_tls_keeps_proxy_classification(mocker: MockerFixture):
    import httpx2

    marker = 'synthetic-proxy-protocol-marker'

    def fail_proxy_tls(request: httpx2.Request) -> httpx2.Response:
        request.extensions['trace']('connection.start_tls.failed', {})
        raise httpx2.RemoteProtocolError(marker)

    mocker.patch('httpx2.HTTPTransport.handle_request', side_effect=fail_proxy_tls)
    issuer_lookup = mocker.patch('datadog_checks.base.utils.http.create_socket_connection')
    client = create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2')
    try:
        with pytest.raises(HTTPClientConnectionError) as exc:
            client.get('https://origin.test/', proxies={'https': 'https://proxy.test/'})
        assert not isinstance(exc.value, HTTPClientSSLError)
        issuer_lookup.assert_not_called()
        assert marker not in ''.join(traceback.format_exception(exc.value))
    finally:
        client.close()


@pytest.mark.integration
@pytest.mark.skipif(ON_WINDOWS, reason='AF_UNIX is not supported by Python on Windows')
@pytest.mark.usefixtures('forbid_requests_transport')
def test_unix_socket_request_over_httpx2(uds_path: str):
    check = NeutralCheck('test', {}, [{'http_backend': 'httpx2'}])
    try:
        response = check.http.get(f'unix://{uds_path}/info')
        assert response.status_code == 200
        assert response.text == 'Hello, World!'
    finally:
        check.http.close()


def test_proxy_override_routes_to_explicit_proxy(client: HTTPClient, endpoint: str):
    target = 'http://origin.test/through-proxy'

    assert client.get(target, proxies={'http': endpoint}).text == target


@pytest.mark.parametrize(
    ('scheme', 'proxy_url', 'auth', 'forwarding'),
    [
        ('http', 'http://proxy-user:fixture@proxy.test', ('proxy-user', 'fixture'), True),
        ('http', 'https://proxy-user:fixture@proxy.test', ('proxy-user', 'fixture'), True),
        ('http', 'http://proxy.test', None, False),
        ('https', 'http://proxy-user:fixture@proxy.test', ('proxy-user', 'fixture'), False),
        ('http', 'socks5h://proxy-user:fixture@proxy.test', ('proxy-user', 'fixture'), False),
        ('http', None, None, False),
    ],
    ids=['http-proxy', 'https-proxy', 'unauthenticated', 'tls-tunnel', 'socks', 'direct'],
)
def test_httpx2_uses_selected_proxy_auth_for_http_forwarding(
    scheme: str, proxy_url: str | None, auth: tuple[str, str] | None, forwarding: bool, mocker: MockerFixture
):
    import httpx2

    from datadog_checks.base.utils.httpx2_adapter import HTTPX2Adapter

    transport = mocker.patch('httpx2.HTTPTransport')
    transport.return_value.handle_request.side_effect = lambda request: httpx2.Response(200, request=request)
    adapter = HTTPX2Adapter(
        {'tls_verify': True}, use_host_header=False, server_name=None, verify_proxy=False, client_cert_error=None
    )
    mocker.patch.object(adapter, '_create_origin_context')
    sentinels = {'Proxy-Authorization': 'Test prepared', 'Authorization': 'Test origin'}
    request = requests.Request('GET', f'{scheme}://origin.test/', headers=sentinels).prepare()
    proxies = {f'{scheme}://origin.test': proxy_url, 'all': 'http://other.test'} if proxy_url else {}
    try:
        # The same precedence applies when a transport from the previous send is reused.
        for _ in range(2):
            with adapter.send(request, proxies=proxies) as response:
                assert response.status_code == 200
            wire_request = transport.return_value.handle_request.call_args.args[0]
            assert wire_request.headers.get('Proxy-Authorization') == (None if forwarding else 'Test prepared')
            assert wire_request.headers['Authorization'] == 'Test origin'
            assert request.headers == sentinels
        proxy = transport.call_args.kwargs['proxy']
        if proxy_url:
            assert proxy.url.host == 'proxy.test'
            assert proxy.auth == auth
        else:
            assert proxy is None
    finally:
        adapter.close()


@pytest.mark.usefixtures('forbid_requests_transport')
def test_httpx2_default_linux_https_proxy_tunnel_uses_strict_dns_identity(mocker: MockerFixture):
    import httpx2

    # Inspect the proxy policy at the transport boundary without making a TLS connection.
    default_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    default_flags = default_context.verify_flags
    mocker.patch('platform.system', return_value='Linux')
    create_default = mocker.patch('httpcore2.default_ssl_context', return_value=default_context)
    mocker.patch.object(httpx2.HTTPTransport, 'handle_request', return_value=httpx2.Response(200))
    new_transport = mocker.patch('httpx2.HTTPTransport', wraps=httpx2.HTTPTransport)
    client = create_http_client({'skip_proxy': True, 'tls_verify': False}, {}, agnostic=True, backend='httpx2')
    try:
        assert client.get('https://origin.test/', proxies={'https': 'https://proxy.test/'}).status_code == 200
        options = new_transport.call_args.kwargs
        proxy_context = options['proxy'].ssl_context
        assert proxy_context is default_context
        assert options['verify'] is not proxy_context
        assert proxy_context.check_hostname
        assert proxy_context.verify_mode == ssl.CERT_REQUIRED
        assert not proxy_context.hostname_checks_common_name
        assert proxy_context.verify_flags == default_flags
        create_default.assert_called_once_with()
    finally:
        client.close()


@pytest.mark.usefixtures('forbid_requests_transport')
def test_httpx2_socks5h_sends_hostname_to_proxy(mocker: MockerFixture):
    destinations: list[tuple[str, int]] = []
    request_lines: list[bytes] = []

    class SocksHandler(StreamRequestHandler):
        timeout = 3

        def handle(self) -> None:
            version, method_count = self.rfile.read(2)
            assert version == 5 and b'\x00' in self.rfile.read(method_count)
            self.wfile.write(b'\x05\x00')  # SOCKS5, no authentication.

            assert self.rfile.read(4) == b'\x05\x01\x00\x03'  # CONNECT by hostname.
            host_length = self.rfile.read(1)[0]
            host = self.rfile.read(host_length).decode('ascii')
            port = int.from_bytes(self.rfile.read(2), 'big')
            destinations.append((host, port))
            self.wfile.write(b'\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00')  # Success, IPv4 bound address.

            # Serve the fixture response in the tunnel without opening an upstream connection.
            request_lines.append(self.rfile.readline())
            while self.rfile.readline() not in (b'\r\n', b''):
                pass
            self.wfile.write(b'HTTP/1.1 200 OK\r\nContent-Length: 7\r\nConnection: close\r\n\r\nproxied')

    resolve = socket.getaddrinfo

    def reject_destination_lookup(host: str | bytes | None, *args, **kwargs) -> list:
        assert host not in ('origin.test', b'origin.test'), 'Agent must not resolve the destination hostname'
        return resolve(host, *args, **kwargs)

    with run_server(TCPServer(('127.0.0.1', 0), SocksHandler)) as server:
        host, port = server.server_address
        mocker.patch('socket.getaddrinfo', side_effect=reject_destination_lookup)
        client = create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2')
        try:
            response = client.get(
                'http://origin.test/through-proxy', proxies={'http': f'socks5h://{host}:{port}'}, timeout=(3, 3)
            )
            assert response.status_code == 200
            assert response.text == 'proxied'
            assert destinations == [('origin.test', 80)]
            assert request_lines == [b'GET /through-proxy HTTP/1.1\r\n']
        finally:
            client.close()


@pytest.mark.parametrize('route', ['direct', 'proxied', 'redirect-to-proxy'])
@pytest.mark.usefixtures('forbid_requests_transport')
def test_httpx2_recovers_issuers_only_on_direct_tls_failure(route: str, mocker: MockerFixture):
    import httpx2

    origin = 'https://origin.test:443/'
    proxy = 'socks5h://proxy.test:1080'
    proxies = {
        'http': '',
        'https': '',
        'all': '',
        'https://other.test' if route == 'direct' else 'https://origin.test': proxy,
    }

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.scheme == 'http':
            return httpx2.Response(302, headers={'Location': origin})
        try:
            raise ssl.SSLError('synthetic origin TLS failure')
        except ssl.SSLError as exc:
            raise httpx2.ConnectError(str(exc)) from exc

    send = mocker.patch('httpx2.HTTPTransport.handle_request', side_effect=respond)
    recover = mocker.patch('datadog_checks.base.utils.http.RequestsWrapper.fetch_intermediate_certs', return_value=[])
    client = create_http_client({}, {}, agnostic=True, backend='httpx2', aia_chasing_max_depth=1)
    try:
        url = 'http://entry.test/' if route == 'redirect-to-proxy' else origin
        with pytest.raises(HTTPClientSSLError, match='synthetic origin TLS failure'):
            client.get(url, proxies=proxies)
        if route == 'direct':
            recover.assert_called_once_with('origin.test', 443)
        else:
            recover.assert_not_called()
        assert send.call_count == (2 if route == 'redirect-to-proxy' else 1)
    finally:
        client.close()


@pytest.mark.usefixtures('forbid_requests_transport')
def test_httpx2_preserves_tls_failure_after_nonpersistent_http_redirect(mocker: MockerFixture):
    import httpx2

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.scheme == 'http':
            return httpx2.Response(302, headers={'Location': 'https://origin.test/'})
        try:
            raise ssl.SSLError('synthetic redirect TLS failure')
        except ssl.SSLError as exc:
            raise httpx2.ConnectError(str(exc)) from exc

    send = mocker.patch('httpx2.HTTPTransport.handle_request', side_effect=respond)
    recover = mocker.patch('datadog_checks.base.utils.http.RequestsWrapper.fetch_intermediate_certs', return_value=[])
    client = create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2', aia_chasing_max_depth=1)
    try:
        with pytest.raises(HTTPClientSSLError, match='synthetic redirect TLS failure'):
            client.get('\u00a0HTTP://entry.test/', verify=True, persist=False)
        recover.assert_not_called()
        assert send.call_count == 2
    finally:
        client.close()


@pytest.mark.usefixtures('forbid_requests_transport')
def test_httpx2_malformed_selected_proxy_reports_safe_invalid_url(mocker: MockerFixture):
    send = mocker.patch('httpx2.HTTPTransport.handle_request')
    marker = 'synthetic-proxy-credential'
    client = create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2')
    try:
        with pytest.raises(HTTPClientInvalidURLError) as exc:
            client.get(
                'http://origin.test/',
                proxies={
                    'http://origin.test': f'http://user:{marker}@proxy.test:not-a-port',
                    'http': 'http://other.test',
                },
            )
        assert 'proxy URL' in str(exc.value)
        assert marker not in ''.join(traceback.format_exception(exc.value))
        send.assert_not_called()
    finally:
        client.close()


@pytest.mark.parametrize('scheme', ['socks4', 'socks4a', 'socks5'])
def test_unsupported_proxy_fails_before_connecting(scheme: str, monkeypatch: pytest.MonkeyPatch):
    def no_transport(*args: object, **kwargs: object) -> None:
        pytest.fail('The backend tried to send via an unsupported proxy')

    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', no_transport)
    monkeypatch.setattr('httpx2.HTTPTransport.handle_request', no_transport)
    check = NeutralCheck('test', {}, [{'http_backend': 'httpx2'}])
    try:
        with pytest.raises(ConfigurationError, match='httpx2.*proxy') as exc:
            check.http.get('http://origin.test', proxies={'http': f'{scheme}://user:secret@proxy.test:1080'})
        assert 'secret' not in str(exc.value)
    finally:
        check.http.close()


@pytest.mark.parametrize(
    ('url', 'host'),
    [
        ('https://origin.test', 'other.test'),
        ('https://origin.test:8443', 'origin.test:8443'),
        ('https://origin.test', '[origin.test]'),
        ('https://[::1]:8443', '[::1]:8443'),
        ('https://[::1]', '[::2]'),
        ('https://[::1]', '[::1'),
        ('https://[::1]', '[[::1]]'),
    ],
)
def test_host_header_tls_override_fails_before_connecting(monkeypatch: pytest.MonkeyPatch, url: str, host: str):
    def no_transport(*args: object, **kwargs: object) -> None:
        pytest.fail('The backend tried to send with an unsupported TLS identity override')

    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', no_transport)
    monkeypatch.setattr('httpx2.HTTPTransport.handle_request', no_transport)
    check = NeutralCheck(
        'test',
        {},
        [
            {
                'http_backend': 'httpx2',
                'tls_use_host_header': True,
                'headers': {'Host': host},
            }
        ],
    )
    try:
        with pytest.raises(ConfigurationError, match='tls_use_host_header'):
            check.http.get(url)
    finally:
        check.http.close()


@pytest.mark.usefixtures('forbid_requests_transport')
def test_auth_retry_uses_selected_transport(endpoint: str):
    check = NeutralCheck(
        'test', {}, [{'http_backend': 'httpx2', 'auth_type': 'digest', 'username': 'user', 'password': 'pass'}]
    )
    try:
        response = check.http.get(f'{endpoint}/digest', proxies={'http': ''})
        assert response.status_code == 200
        assert response.history[0].status_code == 401
        assert response.json()['Authorization'].startswith('Digest username="user", realm="contract",')
    finally:
        check.http.close()


@pytest.mark.usefixtures('forbid_requests_transport')
def test_oauth_token_fetch_uses_selected_transport(endpoint: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('OAUTHLIB_INSECURE_TRANSPORT', '1')
    check = NeutralCheck(
        'test',
        {},
        [
            {
                'http_backend': 'httpx2',
                'skip_proxy': True,
                'auth_token': {
                    'reader': {
                        'type': 'oauth',
                        'url': f'{endpoint}/token',
                        'client_id': 'client',
                        'client_secret': 'secret',
                    },
                    'writer': {'type': 'header', 'name': 'Authorization', 'value': 'Bearer <TOKEN>'},
                },
            }
        ],
    )
    try:
        assert check.http.get(endpoint).json()['Authorization'] == 'Bearer test-token'
    finally:
        check.http.close()


@pytest.mark.parametrize('backend', ['requests', 'httpx2'])
def test_oauth_invalid_ca_bundle_raises_neutral_ssl_error(backend: str, tmp_path: Path, mocker: MockerFixture):
    ca_bundle = tmp_path / 'invalid.pem'
    ca_bundle.write_text('not a certificate', encoding='ascii')
    # Stub socket setup so bundle loading can be tested without network I/O.
    mocker.patch('urllib3.util.connection.create_connection')
    mocker.patch('httpx2.HTTPTransport.handle_request', side_effect=AssertionError('Unexpected request'))
    client = create_http_client(
        {
            'auth_token': {
                'reader': {
                    'type': 'oauth',
                    'url': 'https://token.test/',
                    'client_id': 'client',
                    'client_secret': 'fixture',
                    'options': {'verify': str(ca_bundle), 'proxies': {'https': '', 'all': ''}},
                },
                'writer': {'type': 'header', 'name': 'Authorization', 'value': 'Bearer <TOKEN>'},
            }
        },
        {},
        agnostic=True,
        backend=backend,
    )
    try:
        with pytest.raises(HTTPClientSSLError) as exc:
            client.get('https://origin.test/')
        assert exc.value.request.url == 'https://token.test/'
    finally:
        client.close()


@pytest.mark.usefixtures('forbid_requests_transport')
def test_dcos_token_fetch_uses_selected_transport(endpoint: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('no_proxy', '127.0.0.1')
    check = NeutralCheck(
        'test',
        {},
        [
            {
                'http_backend': 'httpx2',
                'skip_proxy': True,
                'auth_token': {
                    'reader': {
                        'type': 'dcos_auth',
                        'login_url': f'{endpoint}/dcos/token',
                        'service_account': 'datadog_agent',
                        'private_key_path': str(Path(FIXTURE_PATH) / 'dcos' / 'private-key.pem'),
                    },
                    'writer': {'type': 'header', 'name': 'Authorization', 'value': 'token=<TOKEN>'},
                },
            }
        ],
    )
    try:
        assert check.http.get(endpoint).json()['Authorization'] == 'token=test-dcos-token'
    finally:
        check.http.close()
