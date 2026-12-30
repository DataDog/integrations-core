# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import base64
import ssl
from collections.abc import Iterator
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx2
import pytest
from pytest_mock import MockerFixture

from datadog_checks.base.errors import ConfigurationError
from datadog_checks.base.utils.http import create_http_client
from datadog_checks.base.utils.http_exceptions import (
    HTTPClientLineTooLongError,
    HTTPClientPeerCertUnavailableError,
    HTTPClientSSLError,
    HTTPCookieConflictError,
)

from .common import run_server
from .test_backend_contract import ContractHandler, endpoint  # noqa: F401
from .test_tls_and_certs import ca_bundle_endpoint  # noqa: F401

pytestmark = pytest.mark.unit


def test_request_options_append_query_and_merge_headers(mocker: MockerFixture):
    def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.url.params.get_list('key') == ['url', 'option']
        assert request.headers.get_list('X-Default') == ['extra']
        assert request.headers['X-Keep'] == 'configured'
        return httpx2.Response(204)

    mocker.patch.object(httpx2.HTTPTransport, 'handle_request', side_effect=respond)
    with closing(
        create_http_client(
            {'skip_proxy': True, 'headers': {'X-Keep': 'configured', 'X-Default': 'configured'}},
            {},
            agnostic=True,
            backend='httpx2',
        )
    ) as client:
        client.get(
            'http://example.invalid/?key=url',
            params={'key': 'option'},
            headers={'X-Default': 'request'},
            extra_headers={'x-default': 'extra'},
        )


def test_netrc_is_ignored_and_explicit_auth_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
):
    netrc = tmp_path / 'test.netrc'
    netrc.write_text('machine example.invalid login test-user password fixture', encoding='ascii')
    monkeypatch.setenv('NETRC', str(netrc))
    monkeypatch.setenv('no_proxy', 'example.invalid')
    seen = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers.get('Authorization'))
        return httpx2.Response(204)

    mocker.patch.object(httpx2.HTTPTransport, 'handle_request', side_effect=respond)
    with closing(create_http_client({}, {}, agnostic=True, backend='httpx2')) as client:
        client.get('http://example.invalid/', persist=True)
        client.trust_env = False
        client.get('http://example.invalid/', persist=True)
        client.trust_env = True
        client.options['auth'] = ('configured', 'fixture')
        client.get('http://example.invalid/', persist=True)
        client.disable_auth()
        client.get('http://example.invalid/', auth=None, persist=True)
        client.get('http://example.invalid/', auth=('explicit', 'fixture'), persist=False)
        assert client.trust_env

    assert seen == [
        None,
        None,
        'Basic ' + base64.b64encode(b'configured:fixture').decode(),
        None,
        'Basic ' + base64.b64encode(b'explicit:fixture').decode(),
    ]


def test_disable_auth_suppresses_automatic_url_credentials(mocker: MockerFixture):
    seen: list[str | None] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers.get('Authorization'))
        return httpx2.Response(204)

    mocker.patch.object(httpx2.HTTPTransport, 'handle_request', side_effect=respond)
    url = 'http://fixture:synthetic@example.invalid/'
    with closing(create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2')) as client:
        client.get(url)
        client.disable_auth()
        client.get(url, auth=None)
        client.get(url, headers={'Authorization': 'Bearer explicit'})
        client.get(url, auth=('explicit', 'fixture'))

    assert seen == [
        'Basic ' + base64.b64encode(b'fixture:synthetic').decode(),
        None,
        'Bearer explicit',
        'Basic ' + base64.b64encode(b'explicit:fixture').decode(),
    ]


@pytest.mark.parametrize(
    ('instance', 'url', 'message'),
    [
        ({}, 'unix:///synthetic/socket', 'Unix socket'),
        ({'auth_type': 'digest', 'username': 'fixture'}, 'http://example.invalid/', 'Digest'),
        ({'auth_token': {'reader': {}, 'writer': {}}}, 'http://example.invalid/', 'auth_token'),
        ({'tls_use_host_header': True}, 'https://example.invalid/', 'tls_use_host_header'),
        (
            {'headers': {'Proxy-Authorization': 'Basic fixture'}},
            'http://example.invalid/',
            'proxy credentials in the proxy URL',
        ),
        (
            {'skip_proxy': False, 'proxy': {'http://*.invalid': 'http://proxy.invalid'}},
            'http://example.invalid/',
            'exact HTTP',
        ),
    ],
)
def test_unsupported_configuration_fails_before_send(instance: dict, url: str, message: str, mocker: MockerFixture):
    send = mocker.patch.object(httpx2.HTTPTransport, 'handle_request', side_effect=AssertionError('Unexpected send'))
    with pytest.raises(ConfigurationError, match=message):
        with closing(
            create_http_client({'skip_proxy': True, **instance}, {}, agnostic=True, backend='httpx2')
        ) as client:
            client.get(url)
    send.assert_not_called()


@pytest.mark.parametrize('decode_unicode', [False, True])
def test_streamed_lines_preserve_fragmented_line_endings(decode_unicode: bool, mocker: MockerFixture):
    class Body(httpx2.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield from (b'caf', b'\xc3', b'\xa9\r', b'\n\nla', b'st')

    mocker.patch.object(
        httpx2.HTTPTransport,
        'handle_request',
        return_value=httpx2.Response(200, headers={'Content-Type': 'text/plain; charset=utf-8'}, stream=Body()),
    )
    with closing(create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2')) as client:
        with client.get('http://example.invalid/', stream=True) as response:
            expected = ['café', '', 'last']
            assert list(response.iter_lines(decode_unicode=decode_unicode)) == (
                expected if decode_unicode else [line.encode() for line in expected]
            )


def test_streamed_line_limit_closes_nonpersistent_response(mocker: MockerFixture):
    class Body(httpx2.SyncByteStream):
        closed = False

        def __iter__(self) -> Iterator[bytes]:
            yield b'ok\n12'
            yield b'3456\n'

        def close(self) -> None:
            self.closed = True

    body = Body()
    mocker.patch.object(httpx2.HTTPTransport, 'handle_request', return_value=httpx2.Response(200, stream=body))
    close_client = mocker.spy(httpx2.Client, 'close')
    with closing(create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2')) as client:
        client.max_line_size = 5
        with client.get('http://example.invalid/', stream=True, persist=False) as response:
            lines = response.iter_lines()
            assert next(lines) == b'ok'
            with pytest.raises(HTTPClientLineTooLongError):
                next(lines)
            assert body.closed
            close_client.assert_called_once()


def test_cookie_scope_and_attributes_survive_persistent_requests(mocker: MockerFixture):
    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == '/login':
            return httpx2.Response(200, headers={'Set-Cookie': 'session=original; Domain=example.invalid; Secure'})
        return httpx2.Response(200, text=request.headers.get('Cookie', ''))

    mocker.patch.object(httpx2.HTTPTransport, 'handle_request', side_effect=respond)
    with closing(create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2')) as client:
        client.get('https://example.invalid/login', persist=True)
        cookies = client.cookies
        cookies.set('session', 'updated', domain='.EXAMPLE.INVALID')
        cookies.set('session', 'other', domain='other.invalid')
        with pytest.raises(HTTPCookieConflictError):
            cookies.get('session')
        assert client.get('http://example.invalid/', persist=True).text == ''
        assert client.get('https://sub.example.invalid/', persist=True).text == 'session=updated'
        assert client.get('https://sub.example.invalid/', persist=False).text == ''
        cookies.delete('session', domain='.EXAMPLE.INVALID', path='/')
        cookies.delete('session', domain='.EXAMPLE.INVALID', path='/')
        assert cookies.get('session') == 'other'
    assert cookies.get('session') is None


def test_per_request_tls_verification_does_not_reuse_unverified_connection(
    ca_bundle_endpoint: tuple[str, Path],  # noqa: F811
):
    url, root = ca_bundle_endpoint
    with closing(
        create_http_client({'skip_proxy': True, 'tls_verify': False}, {}, agnostic=True, backend='httpx2')
    ) as client:
        assert client.get(url, persist=True).text == 'ok'
        with pytest.raises(HTTPClientSSLError):
            client.get(url, verify=True, persist=True)
        with client.get(url, verify=str(root), persist=True, stream=True) as response:
            assert isinstance(response.get_peer_cert(binary_form=True, raise_if_unavailable=True), bytes)
            assert isinstance(response.get_peer_cert(raise_if_unavailable=True), dict)
            assert response.text == 'ok'
        with pytest.raises(HTTPClientPeerCertUnavailableError):
            response.get_peer_cert(raise_if_unavailable=True)


def test_direct_http_without_redirects_does_not_load_client_certificate(endpoint: str, tmp_path: Path):  # noqa: F811
    instance = {'skip_proxy': True, 'tls_cert': str(tmp_path / 'missing.pem')}
    with closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
        with client.get(f'{endpoint}/final', allow_redirects=False, persist=True) as response:
            assert response.status_code == 200
        with pytest.raises(HTTPClientSSLError, match='Cannot load TLS client certificate or key'):
            client.get('https://example.invalid/', allow_redirects=False, persist=True)


def test_invalid_local_client_certificate_is_reported_before_send(tmp_path: Path, mocker: MockerFixture):
    class ClientCertError(OSError):
        pass

    send = mocker.patch.object(httpx2.HTTPTransport, 'handle_request', side_effect=AssertionError('Unexpected send'))
    with closing(
        create_http_client(
            {'skip_proxy': True}, {}, agnostic=True, backend='httpx2', tls_client_cert_error=ClientCertError
        )
    ) as client:
        with pytest.raises(ClientCertError, match='Cannot load TLS client certificate or key'):
            client.get('https://example.invalid/', cert=str(tmp_path / 'missing.pem'))
    send.assert_not_called()


@pytest.mark.parametrize(
    'cert,key,password',
    [
        pytest.param('client.pem', 'client.key', 'configured-password', id='same-identity'),
        pytest.param('other.pem', 'client.key', '', id='different-certificate'),
        pytest.param('client.pem', 'other.key', '', id='different-key'),
    ],
)
def test_per_request_client_certificate_password(cert: str, key: str, password: str, mocker: MockerFixture):
    def load_key(certfile: str, *, keyfile: str, password: str | None) -> None:
        assert password is not None, 'A missing explicit password can trigger a prompt'
        if not password:
            raise ssl.SSLError('Encrypted key requires a password')

    load = mocker.patch.object(ssl.SSLContext, 'load_cert_chain', side_effect=load_key)
    send = mocker.patch.object(httpx2.HTTPTransport, 'handle_request', return_value=httpx2.Response(204))
    instance = {
        'skip_proxy': True,
        'tls_cert': 'client.pem',
        'tls_private_key': 'client.key',
        'tls_private_key_password': 'configured-password',
    }
    with closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
        if password:
            assert client.get('https://example.invalid/', cert=(cert, key)).status_code == 204
        else:
            with pytest.raises(HTTPClientSSLError, match='Cannot load TLS client certificate or key'):
                client.get('https://example.invalid/', cert=(cert, key))
            send.assert_not_called()
    load.assert_called_once_with(cert, keyfile=key, password=password)


def test_environment_proxy_and_no_proxy_use_native_url_patterns(
    endpoint: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv('http_proxy', endpoint)
    monkeypatch.setenv('no_proxy', '')
    url = f'{endpoint}/through-proxy'

    with closing(create_http_client({}, {}, agnostic=True, backend='httpx2')) as client:
        assert client.get(url, persist=False).text == url  # A forward proxy receives an absolute request target.
        monkeypatch.setenv('no_proxy', endpoint)
        assert client.get(url, persist=False).headers['Content-Type'] == 'application/json'
        monkeypatch.setenv('no_proxy', '')
        client.trust_env = False
        assert client.get(url, persist=False).headers['Content-Type'] == 'application/json'


def test_environment_bypass_does_not_override_an_explicit_proxy(
    endpoint: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv('no_proxy', endpoint)
    with closing(create_http_client({'proxy': {'http': endpoint}}, {}, agnostic=True, backend='httpx2')) as client:
        url = f'{endpoint}/through-proxy'
        assert client.get(url).text == url


@pytest.mark.parametrize(('proxy_key', 'destination'), [('http://LOCALHOST', 'localhost'), ('http://[::1]', '[::1]')])
def test_exact_proxy_host_uses_normalized_destination(endpoint: str, proxy_key: str, destination: str):  # noqa: F811
    port = endpoint.rsplit(':', 1)[1]
    url = f'http://{destination}:{port}/through-proxy'
    instance = {'proxy': {proxy_key: endpoint}}
    with closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
        with client.get(url) as response:
            assert response.text == url
        with client.get(f'{endpoint}/direct') as response:
            assert response.headers['Content-Type'] == 'application/json'


@pytest.mark.parametrize('destination', ['[2001:db8::a]', '[2001:DB8:0:0:0:0:0:A]'])
def test_exact_ipv6_proxy_host_matches_equivalent_addresses(endpoint: str, destination: str):  # noqa: F811
    url = f'http://{destination}/through-proxy'
    instance = {'proxy': {'http': 'http://127.0.0.1:1', 'http://[2001:DB8::A]': endpoint}}
    with closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
        with client.get(url, timeout=1) as response:
            assert response.text == url


def test_unscoped_ipv6_proxy_host_does_not_match_a_scoped_address(endpoint: str):  # noqa: F811
    instance = {'proxy': {'http': endpoint, 'http://[fe80::1]': endpoint}}
    with closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
        with pytest.raises(ConfigurationError, match='scoped IPv6'):
            client.get('http://[fe80::1%25fixture]/')


@pytest.mark.parametrize('suffix', [':80', '/path', '?', '#'])
def test_exact_proxy_host_rejects_extra_url_components(suffix: str, mocker: MockerFixture):
    send = mocker.patch.object(httpx2.HTTPTransport, 'handle_request', side_effect=AssertionError('Unexpected send'))
    instance = {'proxy': {f'http://LOCALHOST{suffix}': 'http://proxy.invalid'}}
    with closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
        with pytest.raises(ConfigurationError, match='exact HTTP'):
            client.get('http://localhost/')
    send.assert_not_called()


@pytest.fixture
def proxy_pair(endpoint: str) -> Iterator[tuple[str, str]]:  # noqa: F811
    class SecondProxy(ContractHandler):
        def do_GET(self) -> None:
            self.respond(200, b'second proxy')

    with run_server(ThreadingHTTPServer(('127.0.0.1', 0), SecondProxy)) as proxy:
        yield endpoint, f'http://127.0.0.1:{proxy.server_port}'


@pytest.mark.parametrize(('delimiter', 'scope'), [('%25', 'fixture'), ('%25', '25fixture'), ('%', 'fixture')])
def test_exact_proxy_host_matches_scoped_ipv6(proxy_pair: tuple[str, str], delimiter: str, scope: str):
    first, second = proxy_pair
    key = f'http://[fe80::1{delimiter}{scope}]'
    url = f'http://[fe80::1%25{scope}]:8080/through-proxy'
    instance = {'proxy': {'http': first, 'http://[fe80::1]': first, key: second}}
    with closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
        assert client.get(url, timeout=1).text == 'second proxy'


def test_per_call_proxy_overrides_equivalent_default_keys(proxy_pair: tuple[str, str]):
    first, second = proxy_pair
    url = 'http://localhost/through-proxy'
    instance = {'proxy': {'http': 'http://127.0.0.1:1', 'http://LOCALHOST': first, 'http://localhost': first}}
    with closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
        assert client.get(url, persist=True).text == url
        assert client.get(url, proxies={'http://LOCALHOST': second}, persist=True).text == 'second proxy'
        assert client.get(url, persist=True).text == url


def test_persistent_proxy_uses_last_equivalent_key(proxy_pair: tuple[str, str]):
    first, second = proxy_pair
    url = 'http://localhost/through-proxy'
    routes = {'http': 'http://127.0.0.1:1', 'http://LOCALHOST': first, 'http://localhost': second}
    reversed_routes = dict(reversed(list(routes.items())))
    with closing(create_http_client({}, {}, agnostic=True, backend='httpx2')) as client:
        assert client.get(url, proxies=routes, persist=True).text == 'second proxy'
        assert client.get(url, proxies=reversed_routes, persist=True).text == url


def test_independent_proxy_tls_requires_explicit_proxy_configuration(mocker: MockerFixture):
    send = mocker.patch.object(httpx2.HTTPTransport, 'handle_request', side_effect=AssertionError('Unexpected send'))
    with closing(create_http_client({}, {}, agnostic=True, backend='httpx2', tls_verify_proxy=True)) as client:
        with pytest.raises(ConfigurationError, match='explicit proxy'):
            client.get('https://example.invalid/')
    send.assert_not_called()


def test_environment_proxy_is_selected_again_on_redirect(endpoint: str, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    target = f'{endpoint}/final'
    origin_requests: list[str] = []

    class RedirectHandler(ContractHandler):
        def do_GET(self) -> None:
            origin_requests.append(self.path)
            self.respond(302, Location=target)

    with run_server(ThreadingHTTPServer(('127.0.0.1', 0), RedirectHandler)) as origin:
        start = f'http://127.0.0.1:{origin.server_port}'
        monkeypatch.setenv('no_proxy', start)
        monkeypatch.setenv('http_proxy', endpoint)
        with closing(create_http_client({}, {}, agnostic=True, backend='httpx2')) as client:
            with client.get(f'{start}/start') as response:
                assert [hop.status_code for hop in response.history] == [302]
                assert response.text == target  # The proxy echoes the absolute request target.

    assert origin_requests == ['/start']


def test_redirect_across_agent_proxy_bypass_boundary(mocker: MockerFixture):
    instance = {'proxy': {'http': 'http://proxy.invalid', 'no_proxy': ['start.invalid']}}
    send = mocker.patch.object(
        httpx2.HTTPTransport,
        'handle_request',
        return_value=httpx2.Response(302, headers={'Location': 'http://end.invalid/final'}),
    )
    with closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
        with pytest.raises(ConfigurationError, match='proxy bypass boundary'):
            client.get('http://start.invalid/start')
    send.assert_called_once()
