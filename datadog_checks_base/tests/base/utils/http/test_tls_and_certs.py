# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import base64
import datetime
import json
import logging
import socket
import socketserver
import ssl
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from errno import EADDRNOTAVAIL, EAFNOSUPPORT
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv6Address
from pathlib import Path
from tempfile import TemporaryDirectory

import mock
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtendedKeyUsageOID, NameOID
from pytest_mock import MockerFixture
from requests import Response
from requests.adapters import HTTPAdapter
from requests.exceptions import SSLError

from datadog_checks.base.stubs.http import FakeHTTPResponse
from datadog_checks.base.utils import http as http_module
from datadog_checks.base.utils import kube_client
from datadog_checks.base.utils.http import RequestsWrapper, create_http_client, load_x509_certificates
from datadog_checks.base.utils.http_exceptions import HTTPClientRequestError, HTTPClientSSLError
from datadog_checks.base.utils.kube_client import KubernetesClient, KubernetesConfigError
from datadog_checks.base.utils.requests_adapter import HTTPSProxyTLSAdapter
from datadog_checks.base.utils.tls import TlsConfig
from datadog_checks.dev.utils import ON_WINDOWS

from .common import cert_builder, cert_name, private_key, run_server, self_signed_tls_server, write_cert

pytestmark = [pytest.mark.unit]

TEST_CIPHERS = ['AES256-GCM-SHA384', 'AES128-GCM-SHA256']

# Request options used for AIA fetches from a bare RequestsWrapper.
AIA_GET_KWARGS = {
    'proxies': None,
    'timeout': (10.0, 10.0),
    'allow_redirects': False,
    'stream': True,
}


def test_http_client_rejects_malformed_pin():
    with pytest.raises(ValueError, match='40 hexadecimal digits'):
        create_http_client({}, {}, agnostic=True, tls_server_fingerprint='not-a-pin')


@pytest.mark.parametrize(
    'url,instance,options,error',
    [
        ('http://127.0.0.1:1', {}, {}, 'requires HTTPS'),
        ('https://127.0.0.1:1', {'auth_token': {}}, {}, 'auth token handler'),
        ('https://127.0.0.1:1', {'tls_cert': 'synthetic.pem'}, {}, 'client certificate'),
        ('https://127.0.0.1:1', {}, {'cert': ('synthetic.pem', 'synthetic.key')}, 'client certificate'),
    ],
    ids=['http', 'auth-token', 'configured-client-cert', 'request-client-cert'],
)
def test_http_client_rejects_incompatible_pin_options(monkeypatch, url, instance, options, error):
    monkeypatch.setattr(http_module, 'create_auth_token_handler', lambda config: object())
    client = create_http_client(instance, {}, agnostic=True, tls_server_fingerprint='0' * 40)
    try:
        with pytest.raises(HTTPClientRequestError, match=error):
            client.get(url, **options)
    finally:
        client.close()


# Fingerprint failure must precede HTTP parsing; even an explicit redirect opt-in must not forward the request.
@pytest.mark.parametrize('scenario', ['mismatch', 'redirect'])
def test_http_client_pinned_connection(monkeypatch, caplog, tmp_path, scenario):
    requests_seen = []
    request_lines = []

    class TokenHandler(BaseHTTPRequestHandler):
        def parse_request(self):
            request_lines.append(self.raw_requestline)
            return super().parse_request()

        def do_GET(self):
            requests_seen.append((self.path, self.headers.get('Secret')))
            self.send_response(307)
            self.send_header('Location', '/redirect-destination')
            self.end_headers()

        def log_message(self, *args):
            pass

    server, fingerprint, handshakes = self_signed_tls_server(tmp_path, TokenHandler)
    host = f'127.0.0.1:{server.server_port}'
    secret = 'synthetic-service-fabric-secret'
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:1')
    monkeypatch.setenv('NO_PROXY', '')
    pin = '0' * 40 if scenario == 'mismatch' else fingerprint
    client = create_http_client({}, {}, agnostic=True, tls_server_fingerprint=pin)
    with run_server(server):
        try:
            if scenario == 'mismatch':
                with pytest.raises(HTTPClientSSLError) as error:
                    client.get(f'https://{host}/token', headers={'Secret': secret})
                assert secret not in str(error.value)
            else:
                with client.get(f'https://{host}/token', headers={'Secret': secret}, allow_redirects=True) as response:
                    assert response.status_code == 307
        finally:
            client.close()
    assert secret not in caplog.text
    assert requests_seen == ([] if scenario == 'mismatch' else [('/token', secret)])
    assert len(request_lines) == len(requests_seen)
    assert len(handshakes) == 1


def aia_extension(uri):
    return x509.AuthorityInformationAccess(
        [x509.AccessDescription(AuthorityInformationAccessOID.CA_ISSUERS, x509.UniformResourceIdentifier(uri))]
    )


def build_cert(aia_uri=None, common_name='example.test', issuer_name=None):
    key = private_key()
    name = cert_name(common_name)
    builder = cert_builder(name, cert_name(issuer_name or common_name), key)
    if aia_uri:
        builder = builder.add_extension(aia_extension(aia_uri), critical=False)
    return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.DER)


def build_chain(aia_uri):
    root_key, intermediate_key, leaf_key = private_key(), private_key(), private_key()
    root_name = cert_name('Test Root')
    intermediate_name = cert_name('Test Intermediate')
    leaf_name = cert_name('localhost')

    root = (
        cert_builder(root_name, root_name, root_key)
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
        .sign(root_key, hashes.SHA256())
    )
    intermediate = (
        cert_builder(intermediate_name, root_name, intermediate_key)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(root_key, hashes.SHA256())
    )
    leaf = (
        cert_builder(leaf_name, intermediate_name, leaf_key)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(aia_extension(aia_uri), critical=False)
        .sign(intermediate_key, hashes.SHA256())
    )
    return root, intermediate, leaf, leaf_key


class RecordingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.headers.append(dict(self.headers))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.server.body)

    def log_message(self, *args):
        pass


def aia_response(content):
    response = mock.MagicMock()
    response.status_code = 200
    response.headers = {}
    response.iter_content.return_value = iter([content])
    return response


def write_key(path, key):
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )


def _generate_self_signed_der_cert(aia_uri=None):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'test')])
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.datetime.now(datetime.timezone.utc))
        .not_valid_after(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1))
    )
    if aia_uri:
        builder = builder.add_extension(
            x509.AuthorityInformationAccess(
                [
                    x509.AccessDescription(
                        AuthorityInformationAccessOID.CA_ISSUERS, x509.UniformResourceIdentifier(aia_uri)
                    )
                ]
            ),
            critical=False,
        )
    cert = builder.sign(key, hashes.SHA256())
    return cert.public_bytes(serialization.Encoding.DER)


def _generate_cert(subject_cn, issuer_cn, issuer_key, aia_uri=None):
    """Generate a cert signed by a distinct issuer, returning (cert, key) so callers can chain signatures."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject_cn)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn)]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.datetime.now(datetime.timezone.utc))
        .not_valid_after(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1))
    )
    if aia_uri:
        builder = builder.add_extension(
            x509.AuthorityInformationAccess(
                [
                    x509.AccessDescription(
                        AuthorityInformationAccessOID.CA_ISSUERS, x509.UniformResourceIdentifier(aia_uri)
                    )
                ]
            ),
            critical=False,
        )
    cert = builder.sign(issuer_key, hashes.SHA256())
    return cert, key


class TestCert:
    def test_config_default(self):
        instance = {}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        assert http.options['cert'] is None

    def test_config_cert(self):
        instance = {'tls_cert': 'cert'}
        init_config = {}

        with mock.patch.object(ssl.SSLContext, 'load_cert_chain') as mock_load_cert_chain:
            http = RequestsWrapper(instance, init_config)
            http.get('https://example.com')

            assert mock_load_cert_chain.call_count == 1
            assert mock_load_cert_chain.call_args[0][0] == 'cert'

    def test_config_cert_and_private_key(self):
        instance = {'tls_cert': 'cert', 'tls_private_key': 'key'}
        init_config = {}

        with mock.patch.object(ssl.SSLContext, 'load_cert_chain') as mock_load_cert_chain:
            http = RequestsWrapper(instance, init_config)
            http.get('https://example.com')

            assert mock_load_cert_chain.call_count == 1
            assert mock_load_cert_chain.call_args[0][0] == 'cert'
            assert mock_load_cert_chain.call_args[1]["keyfile"] == 'key'

    @pytest.mark.parametrize(
        'options, expected_cert, expected_key',
        [
            pytest.param({}, None, None, id='cert foo'),
            pytest.param({'cert': 'foo'}, 'foo', None, id='cert foo'),
            pytest.param({'cert': ('foo', 'bar')}, 'foo', 'bar', id='cert foo,bar'),
        ],
    )
    def test_request_cert_gets_read(self, options, expected_cert, expected_key):
        '''Test that the request options are set correctly in the new context.'''
        with mock.patch.object(ssl.SSLContext, 'load_cert_chain') as mock_load_cert_chain:
            RequestsWrapper({}, {}).get('https://google.com', **options)

            if options.get('cert') is None:
                assert mock_load_cert_chain.call_count == 0
                return

            mock_load_cert_chain.assert_called_once()
            mock_load_cert_chain.assert_called_with(expected_cert, keyfile=expected_key, password=None)

    def test_missing_ca_cert_file_is_reported(self, tmp_path, caplog):
        missing_ca_cert = str(tmp_path / 'unexisting.crt')
        http = RequestsWrapper({'tls_ca_cert': missing_ca_cert}, {})

        with mock.patch('requests.Session.get'), caplog.at_level(logging.WARNING):
            http.get('https://example.com')

        assert 'TLS CA certificate file not found: {}'.format(missing_ca_cert) in caplog.text

    @pytest.mark.skipif(ON_WINDOWS, reason="Windows uses the default store locations.")
    def test_bad_default_verify_paths_and_fallback_to_certifi(self, monkeypatch, caplog):
        '''The SSL default verify paths can be set incorrectly.'''
        bad_cert_file = "/nonexistent/path/to/ssl/cert.pem"
        bad_cert_dir = "/nonexistent/path/to/ssl/certs"
        monkeypatch.setenv("SSL_CERT_FILE", bad_cert_file)
        monkeypatch.setenv("SSL_CERT_DIR", bad_cert_dir)
        bad_ssl_paths = ssl.DefaultVerifyPaths(
            cafile="None",
            capath="None",
            openssl_cafile_env="SSL_CERT_FILE",
            openssl_capath_env="SSL_CERT_DIR",
            openssl_cafile=bad_cert_file,
            openssl_capath=bad_cert_dir,
        )
        with mock.patch("ssl.get_default_verify_paths", return_value=bad_ssl_paths):
            with mock.patch("requests.Session.get"):
                with caplog.at_level(logging.INFO):
                    http = RequestsWrapper({"tls_verify": True}, {})
                    assert ssl.get_default_verify_paths() == bad_ssl_paths
                    assert http.session.adapters["https://"].ssl_context.get_ca_certs() != []
                    http.get("https://example.com")
            assert 'No CA certificates loaded from system default paths, attempting certifi fallback.' in caplog.text


class TestIgnoreTLSWarning:
    def test_config_default(self):
        instance = {}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        assert http.ignore_tls_warning is False

    def test_config_flag(self):
        instance = {'tls_ignore_warning': True}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        assert http.ignore_tls_warning is True

    def test_init_config_flag(self):
        instance = {}
        init_config = {'tls_ignore_warning': True}

        http = RequestsWrapper(instance, init_config)

        assert http.ignore_tls_warning is True

    def test_instance_and_init_flag(self):
        instance = {'tls_ignore_warning': False}
        init_config = {'tls_ignore_warning': True}

        http = RequestsWrapper(instance, init_config)

        assert http.ignore_tls_warning is False

    def test_default_no_ignore(self, caplog):
        instance = {}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        with caplog.at_level(logging.DEBUG), mock.patch('requests.Session.get'):
            http.get('https://www.google.com', verify=False)

        expected_message = 'An unverified HTTPS request is being made to https://www.google.com'
        for _, level, message in caplog.record_tuples:
            if level == logging.DEBUG and message == expected_message:
                break
        else:
            raise AssertionError('Expected DEBUG log with message `{}`'.format(expected_message))

    def test_default_no_ignore_http(self, caplog):
        instance = {}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        with caplog.at_level(logging.DEBUG), mock.patch('requests.Session.get'):
            http.get('http://www.google.com', verify=False)

        assert sum(1 for _, level, _ in caplog.record_tuples if level == logging.WARNING) == 0

    def test_ignore(self, caplog):
        instance = {'tls_ignore_warning': True}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        with caplog.at_level(logging.DEBUG), mock.patch('requests.Session.get'):
            http.get('https://www.google.com', verify=False)

        expected_message = 'An unverified HTTPS request is being made to https://www.google.com'
        for _, _, message in caplog.record_tuples:
            assert message != expected_message

    def test_default_no_ignore_session(self, caplog):
        instance = {'persist_connections': True}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        with caplog.at_level(logging.DEBUG), mock.patch('requests.Session.get'):
            http.get('https://www.google.com', verify=False)

        expected_message = 'An unverified HTTPS request is being made to https://www.google.com'
        for _, level, message in caplog.record_tuples:
            if level == logging.DEBUG and message == expected_message:
                break
        else:
            raise AssertionError('Expected DEBUG log with message `{}`'.format(expected_message))

    def test_ignore_session(self, caplog):
        instance = {'tls_ignore_warning': True, 'persist_connections': True}
        init_config = {}
        http = RequestsWrapper(instance, init_config)

        with caplog.at_level(logging.DEBUG), mock.patch('requests.Session.get'):
            http.get('https://www.google.com', verify=False)

        expected_message = 'An unverified HTTPS request is being made to https://www.google.com'
        for _, _, message in caplog.record_tuples:
            assert message != expected_message

    def test_init_ignore(self, caplog):
        instance = {}
        init_config = {'tls_ignore_warning': True}
        http = RequestsWrapper(instance, init_config)

        with caplog.at_level(logging.DEBUG), mock.patch('requests.Session.get'):
            http.get('https://www.google.com', verify=False)

        expected_message = 'An unverified HTTPS request is being made to https://www.google.com'
        for _, _, message in caplog.record_tuples:
            assert message != expected_message

    def test_default_init_no_ignore(self, caplog):
        instance = {}
        init_config = {'tls_ignore_warning': False}
        http = RequestsWrapper(instance, init_config)

        with caplog.at_level(logging.DEBUG), mock.patch('requests.Session.get'):
            http.get('https://www.google.com', verify=False)

        expected_message = 'An unverified HTTPS request is being made to https://www.google.com'
        for _, level, message in caplog.record_tuples:
            if level == logging.DEBUG and message == expected_message:
                break
        else:
            raise AssertionError('Expected DEBUG log with message `{}`'.format(expected_message))

    def test_instance_ignore(self, caplog):
        instance = {'tls_ignore_warning': True}
        init_config = {'tls_ignore_warning': False}
        http = RequestsWrapper(instance, init_config)

        with caplog.at_level(logging.DEBUG), mock.patch('requests.Session.get'):
            http.get('https://www.google.com', verify=False)

        expected_message = 'An unverified HTTPS request is being made to https://www.google.com'
        for _, _, message in caplog.record_tuples:
            assert message != expected_message

    def test_instance_no_ignore(self, caplog):
        instance = {'tls_ignore_warning': False}
        init_config = {'tls_ignore_warning': True}
        http = RequestsWrapper(instance, init_config)

        with caplog.at_level(logging.DEBUG), mock.patch('requests.Session.get'):
            http.get('https://www.google.com', verify=False)

        expected_message = 'An unverified HTTPS request is being made to https://www.google.com'
        for _, level, message in caplog.record_tuples:
            if level == logging.DEBUG and message == expected_message:
                break
        else:
            raise AssertionError('Expected DEBUG log with message `{}`'.format(expected_message))


@contextmanager
def ca_bundle_server(
    tmp_path: Path,
    strict_incompatible_chain: bool = False,
    *,
    handler: type[BaseHTTPRequestHandler] | None = None,
) -> Iterator[tuple[str, Path, list[str]]]:
    bundle_path = tmp_path / 'ca.pem'
    cert_path = tmp_path / 'server.pem'
    key_path = tmp_path / 'server.key'
    if strict_incompatible_chain:
        # The leaf lacks an Authority Key Identifier, which strict verification requires.
        root, intermediate, leaf, key = build_chain('http://127.0.0.1:1/unused')
        write_cert(bundle_path, root)
        cert_path.write_bytes(
            leaf.public_bytes(serialization.Encoding.PEM) + intermediate.public_bytes(serialization.Encoding.PEM)
        )
    else:
        key = private_key()
        name = cert_name('localhost')
        cert = (
            cert_builder(name, name, key)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
            .sign(key, hashes.SHA256())
        )
        write_cert(cert_path, cert)
        bundle_path = cert_path
    write_key(key_path, key)
    token_requests: list[str] = []

    class Handler(RecordingHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers['Content-Length']))
            token_requests.append(self.path)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"access_token":"test-token"}')

    server = ThreadingHTTPServer(('127.0.0.1', 0), handler or Handler)
    server.headers = []
    server.body = b'ok'
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    with run_server(server):
        yield f'https://localhost:{server.server_port}', bundle_path, token_requests


@pytest.fixture
def ca_bundle_endpoint(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[tuple[str, Path, list[str]]]:
    with ca_bundle_server(tmp_path, getattr(request, 'param', False)) as endpoint:
        yield endpoint


@pytest.mark.parametrize('backend', ['requests', 'httpx2'])
def test_kerberos_auth_receives_tls_channel_binding(tmp_path: Path, mocker: MockerFixture, backend: str):
    fixture_token = b'fixture-token'
    fixture_header = f'Negotiate {base64.b64encode(fixture_token).decode("ascii")}'

    class NegotiateHandler(RecordingHandler):
        def do_GET(self) -> None:
            if self.headers.get('Authorization') == fixture_header:
                self.send_response(200)
            else:
                self.send_response(401)
                self.send_header('WWW-Authenticate', 'Negotiate')
            self.send_header('Content-Length', '0')
            self.end_headers()

    # Stub the Kerberos exchange, not the auth hook that supplies the channel binding.
    spnego_client = mocker.patch('requests_kerberos.kerberos_.spnego.client')
    spnego_client.return_value.step.return_value = fixture_token
    client = create_http_client(
        {'auth_type': 'kerberos', 'kerberos_auth': 'disabled', 'skip_proxy': True},
        {},
        agnostic=True,
        backend=backend,
        aia_chasing_max_depth=0,
    )
    with closing(client), ca_bundle_server(tmp_path, handler=NegotiateHandler) as (endpoint, bundle, _):
        response = client.get(endpoint, verify=str(bundle), timeout=3)
        assert response.status_code == 200
        spnego_client.assert_called_once()
        binding = spnego_client.call_args.kwargs['channel_bindings']
        cert = x509.load_pem_x509_certificate(bundle.read_bytes())
        assert binding is not None
        assert binding.application_data == b'tls-server-end-point:' + cert.fingerprint(hashes.SHA256())


@pytest.mark.parametrize(
    ('backend', 'persist', 'scheme'),
    [
        ('requests', False, 'http'),
        ('httpx2', False, 'http'),
        ('httpx2', True, 'http'),
        pytest.param(
            'httpx2',
            True,
            'unix',
            marks=pytest.mark.skipif(ON_WINDOWS, reason='AF_UNIX is not supported by Python on Windows'),
        ),
    ],
)
def test_https_redirect_uses_current_request_ca_bundle(
    ca_bundle_endpoint: tuple[str, Path, list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    persist: bool,
    scheme: str,
):
    endpoint, root, _ = ca_bundle_endpoint
    monkeypatch.delenv('REQUESTS_CA_BUNDLE', raising=False)
    monkeypatch.delenv('CURL_CA_BUNDLE', raising=False)

    class RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(302)
            self.send_header('Location', endpoint)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    client = create_http_client({'skip_proxy': True}, {}, agnostic=True, backend=backend, aia_chasing_max_depth=0)
    with ExitStack() as stack:
        stack.enter_context(closing(client))
        if persist:
            previous_path = tmp_path / 'previous'
            previous_path.mkdir()
            previous_endpoint, previous_root, _ = stack.enter_context(ca_bundle_server(previous_path))
            assert client.get(previous_endpoint, verify=str(previous_root), persist=True).text == 'ok'
        if scheme == 'unix':
            # Keep the socket path below the platform's AF_UNIX length limit.
            directory = stack.enter_context(TemporaryDirectory(prefix='dd-'))
            socket_path = str(Path(directory) / 'redirect.sock')
            stack.enter_context(run_server(socketserver.UnixStreamServer(socket_path, RedirectHandler)))
            redirect_url = f'unix://{socket_path}/'
        else:
            redirect = stack.enter_context(run_server(ThreadingHTTPServer(('127.0.0.1', 0), RedirectHandler)))
            redirect_url = f'http://127.0.0.1:{redirect.server_port}'
        response = client.get(redirect_url, verify=str(root), persist=persist)
        assert response.text == 'ok'
        assert [hop.status_code for hop in response.history] == [302]


@pytest.mark.parametrize('instance_verify', [True, False], ids=['explicit-ca', 'explicit-verification'])
def test_httpx2_mixed_case_https_honors_request_verification(
    ca_bundle_endpoint: tuple[str, Path, list[str]], instance_verify: bool
):
    endpoint, root, _ = ca_bundle_endpoint
    url = endpoint.replace('https://', 'HtTpS://', 1)
    client = create_http_client(
        {'skip_proxy': True, 'tls_verify': instance_verify},
        {},
        agnostic=True,
        backend='httpx2',
        aia_chasing_max_depth=0,
    )
    with closing(client):
        if instance_verify:
            assert client.get(url, verify=str(root)).text == 'ok'
        else:
            with pytest.raises(HTTPClientSSLError, match='CERTIFICATE_VERIFY_FAILED'):
                client.get(url, verify=True)


def test_httpx2_prepared_https_url_uses_request_ca_bundle(ca_bundle_endpoint: tuple[str, Path, list[str]]):
    endpoint, root, _ = ca_bundle_endpoint
    with closing(
        create_http_client({'skip_proxy': True}, {}, agnostic=True, backend='httpx2', aia_chasing_max_depth=0)
    ) as client:
        assert client.get(f'\N{NO-BREAK SPACE}{endpoint}', verify=str(root)).text == 'ok'


@pytest.mark.parametrize('bundle_var', ['REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE'])
@pytest.mark.parametrize('backend', ['requests', 'httpx2'])
def test_managed_origin_tls_ignores_requests_ca_bundle(
    ca_bundle_endpoint: tuple[str, Path, list[str]], monkeypatch: pytest.MonkeyPatch, backend: str, bundle_var: str
):
    endpoint, root, _ = ca_bundle_endpoint
    monkeypatch.delenv('REQUESTS_CA_BUNDLE', raising=False)
    monkeypatch.setenv(bundle_var, str(root))
    client = create_http_client({'skip_proxy': True}, {}, agnostic=True, backend=backend, aia_chasing_max_depth=0)

    with closing(client):
        with pytest.raises(HTTPClientSSLError, match='CERTIFICATE_VERIFY_FAILED'):
            client.get(endpoint)
        assert client.get(endpoint, verify=str(root)).text == 'ok'


@pytest.mark.parametrize('backend', ['requests', 'httpx2'])
@pytest.mark.parametrize(
    ('ca_bundle_endpoint', 'malformed'),
    [
        pytest.param(False, False, id='valid-chain'),
        pytest.param(
            True,
            True,
            id='missing-authority-key-identifier',
            marks=pytest.mark.skipif(sys.version_info < (3, 13), reason='urllib3 enables strict verification on 3.13+'),
        ),
    ],
    indirect=['ca_bundle_endpoint'],
)
def test_oauth_token_tls_preserves_requests_verification(
    ca_bundle_endpoint: tuple[str, Path, list[str]], monkeypatch: pytest.MonkeyPatch, backend: str, malformed: bool
):
    endpoint, root, token_requests = ca_bundle_endpoint
    monkeypatch.delenv('REQUESTS_CA_BUNDLE', raising=False)
    monkeypatch.delenv('CURL_CA_BUNDLE', raising=False)
    monkeypatch.setenv('no_proxy', 'localhost')
    instance = {
        'skip_proxy': True,
        'tls_ca_cert': str(root),
        'auth_token': {
            'reader': {
                'type': 'oauth',
                'url': f'{endpoint}/token',
                'client_id': 'client',
                'client_secret': 'secret',
                'options': {'verify': str(root)} if malformed else {},
            },
            'writer': {'type': 'header', 'name': 'Authorization', 'value': 'Bearer <TOKEN>'},
        },
    }
    client = create_http_client(instance, {}, agnostic=True, backend=backend, aia_chasing_max_depth=0)

    with closing(client):
        if malformed:
            with pytest.raises(HTTPClientSSLError, match='Missing Authority Key Identifier'):
                client.get(endpoint)
            assert not token_requests
        else:
            with pytest.raises(HTTPClientSSLError, match='CERTIFICATE_VERIFY_FAILED'):
                client.get(endpoint)
            assert not token_requests
            monkeypatch.setenv('REQUESTS_CA_BUNDLE', str(root))
            assert client.get(endpoint).text == 'ok'
            assert token_requests == ['/token']


@pytest.mark.parametrize('backend', ['requests', 'httpx2'])
def test_tls_server_name_overrides_sni_and_verification_without_changing_host(tmp_path, backend):
    root, intermediate, leaf, leaf_key = build_chain('http://127.0.0.1:1/unused')
    root_path = tmp_path / 'root.pem'
    chain_path = tmp_path / 'chain.pem'
    leaf_key_path = tmp_path / 'leaf.key'
    write_cert(root_path, root)
    chain_path.write_bytes(
        leaf.public_bytes(serialization.Encoding.PEM) + intermediate.public_bytes(serialization.Encoding.PEM)
    )
    write_key(leaf_key_path, leaf_key)

    class KeepAliveHandler(RecordingHandler):
        protocol_version = 'HTTP/1.1'

        def end_headers(self) -> None:
            self.send_header('Content-Length', '2')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1', 0), KeepAliveHandler)
    server.headers = []
    server.body = b'ok'
    handshakes = []
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(chain_path, leaf_key_path)
    context.set_servername_callback(lambda socket, name, context: handshakes.append(name))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    with run_server(server):
        http = create_http_client(
            {'tls_ca_cert': str(root_path), 'skip_proxy': True},
            {},
            agnostic=True,
            backend=backend,
            tls_server_name='localhost',
        )
        try:
            http.trust_env = False
            with http.get(f'https://127.0.0.1:{server.server_port}', stream=True) as response:
                assert response.get_peer_cert(binary_form=True, raise_if_unavailable=True) == leaf.public_bytes(
                    serialization.Encoding.DER
                )
                assert response.text == 'ok'
        finally:
            http.close()
    assert handshakes == ['localhost']
    assert server.headers[0]['Host'] == f'127.0.0.1:{server.server_port}'


def test_httpx2_accepts_host_header_matching_ipv6_url(tmp_path: Path):
    class IPv6Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6

    try:
        server = IPv6Server(('::1', 0), RecordingHandler)
    except OSError as exc:
        if exc.errno in (EADDRNOTAVAIL, EAFNOSUPPORT):
            pytest.skip('IPv6 loopback is unavailable')
        raise

    with server:
        key = private_key()
        name = cert_name('::1')
        cert = (
            cert_builder(name, name, key)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(IPv6Address('::1'))]), critical=False)
            .sign(key, hashes.SHA256())
        )
        cert_path, key_path = tmp_path / 'cert.pem', tmp_path / 'key.pem'
        write_cert(cert_path, cert)
        write_key(key_path, key)
        server.headers = []
        server.body = b'ok'
        handshakes = []
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
        context.set_servername_callback(lambda socket, name, context: handshakes.append(name))
        server.socket = context.wrap_socket(server.socket, server_side=True)

        instance = {
            'headers': {'Host': '[::1]'},
            'tls_use_host_header': True,
            'tls_ca_cert': str(cert_path),
            'skip_proxy': True,
        }
        with run_server(server), closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
            assert client.get(f'https://[::1]:{server.server_port}').text == 'ok'

    assert server.headers[0]['Host'] == '[::1]'
    assert handshakes == [None]


def test_proxy_verification_and_server_name_are_not_generic_instance_options():
    http = create_http_client({'tls_server_name': 'not-used', 'tls_verify_proxy': True}, {})
    try:
        assert 'tls_server_name' not in http.tls_config
        assert 'tls_verify_proxy' not in http.tls_config
    finally:
        http.close()


def test_https_proxy_verification_still_applies_after_http_redirect(monkeypatch):
    http_url = 'http://cluster.example.test/pods'
    https_url = 'https://cluster.example.test/pods'
    seen = []

    def send(adapter, request, **kwargs):
        seen.append((request.url, isinstance(adapter, HTTPSProxyTLSAdapter)))
        response = Response()
        response.url = request.url
        response.request = request
        response.status_code = 302 if request.url == http_url else 200
        if response.status_code == 302:
            response.headers['Location'] = https_url
        response._content = b''
        response._content_consumed = True
        return response

    monkeypatch.setattr(HTTPAdapter, 'send', send)
    http = create_http_client({'tls_verify': False}, {'use_agent_proxy': False}, agnostic=True, tls_verify_proxy=True)
    http.trust_env = False
    try:
        response = http.get(http_url, proxies={'all': 'https://proxy.example.test'})
        assert response.status_code == 200
    finally:
        http.close()
    assert seen == [(http_url, True), (https_url, True)]


@pytest.fixture
def private_ca_https_proxy(tmp_path: Path) -> Iterator[tuple[str, Path, list[str]]]:
    key = private_key()
    name = cert_name('localhost')
    cert = (
        cert_builder(name, name, key)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
        .sign(key, hashes.SHA256())
    )
    ca_bundle = tmp_path / 'proxy-ca.pem'
    key_path = tmp_path / 'proxy.key'
    write_cert(ca_bundle, cert)
    write_key(key_path, key)
    proxy_requests: list[str] = []

    class ProxyHandler(BaseHTTPRequestHandler):
        def do_CONNECT(self) -> None:
            proxy_requests.append(self.path)
            self.send_error(502)

        do_GET = do_CONNECT

        def log_message(self, *args: object) -> None:
            pass

    proxy = ThreadingHTTPServer(('127.0.0.1', 0), ProxyHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(ca_bundle, key_path)
    proxy.socket = context.wrap_socket(proxy.socket, server_side=True)
    with run_server(proxy):
        yield f'https://localhost:{proxy.server_port}', ca_bundle, proxy_requests


@pytest.mark.parametrize('backend', ['requests', 'httpx2'])
@pytest.mark.parametrize('ca_source', ['explicit', 'default'])
def test_oauth_https_proxy_honors_token_ca_bundle(
    private_ca_https_proxy: tuple[str, Path, list[str]], monkeypatch: pytest.MonkeyPatch, backend: str, ca_source: str
):
    proxy_url, ca_bundle, proxy_requests = private_ca_https_proxy
    monkeypatch.delenv('REQUESTS_CA_BUNDLE', raising=False)
    monkeypatch.delenv('CURL_CA_BUNDLE', raising=False)
    origin = 'https://localhost:1'
    options = {'proxies': {'https': proxy_url}, 'timeout': 3}
    instance = {
        'skip_proxy': True,
        'auth_token': {
            'reader': {
                'type': 'oauth',
                'url': f'{origin}/token',
                'client_id': 'client',
                'client_secret': 'secret',
                'options': options,
            },
            'writer': {'type': 'header', 'name': 'Authorization', 'value': 'Bearer <TOKEN>'},
        },
    }
    with (
        closing(create_http_client(instance, {}, agnostic=True, backend=backend)) as client,
        pytest.raises(HTTPClientRequestError, match='CERTIFICATE_VERIFY_FAILED'),
    ):
        client.get(origin)
    assert proxy_requests == []

    if ca_source == 'explicit':
        options['verify'] = str(ca_bundle)
    else:
        monkeypatch.setattr('requests.adapters.DEFAULT_CA_BUNDLE_PATH', str(ca_bundle))
    with (
        closing(create_http_client(instance, {}, agnostic=True, backend=backend)) as client,
        pytest.raises(HTTPClientRequestError, match='502'),
    ):
        client.get(origin)
    # The fixture stops at CONNECT: this isolates the proxy handshake from the token endpoint's TLS.
    assert proxy_requests == ['localhost:1']


@pytest.mark.parametrize('origin_scheme', ['http', 'https'])
@pytest.mark.parametrize('backend', ['requests', 'httpx2'])
def test_neutral_client_verifies_https_proxy_independently(
    private_ca_https_proxy: tuple[str, Path, list[str]], mocker: MockerFixture, origin_scheme: str, backend: str
):
    proxy_url, _, proxy_requests = private_ca_https_proxy
    origin_tls_probe = mocker.patch.object(http_module, 'create_socket_connection')
    with closing(
        create_http_client({'tls_verify': False}, {}, agnostic=True, backend=backend, tls_verify_proxy=True)
    ) as client:
        client.trust_env = False
        with pytest.raises(HTTPClientRequestError, match='CERTIFICATE_VERIFY_FAILED'):
            client.get(f'{origin_scheme}://origin.example.test', proxies={'all': proxy_url})

    assert proxy_requests == []
    origin_tls_probe.assert_not_called()


def test_kubernetes_verifies_https_proxy_even_when_skipping_origin_verification(
    private_ca_https_proxy: tuple[str, Path, list[str]], monkeypatch: pytest.MonkeyPatch
):
    proxy_url, _, proxy_requests = private_ca_https_proxy
    config = {
        'current-context': 'synthetic',
        'contexts': [{'name': 'synthetic', 'context': {'cluster': 'api'}}],
        'clusters': [
            {
                'name': 'api',
                'cluster': {
                    'server': 'https://cluster.example.test',
                    'insecure-skip-tls-verify': True,
                },
            }
        ],
    }
    monkeypatch.setenv('https_proxy', proxy_url)
    monkeypatch.setenv('no_proxy', '')
    with (
        KubernetesClient(kubeconfig=config) as client,
        pytest.raises(HTTPClientRequestError, match='CERTIFICATE_VERIFY_FAILED'),
    ):
        client.list('pods')
    assert proxy_requests == []


def test_kubernetes_uses_rotated_file_backed_client_certificate(tmp_path, monkeypatch, mocker):
    root, intermediate, leaf, leaf_key = build_chain('http://127.0.0.1:1/unused')
    ca_file, server_cert, server_key = (tmp_path / name for name in ('ca.pem', 'server.pem', 'server.key'))
    write_cert(ca_file, root)
    server_cert.write_bytes(
        leaf.public_bytes(serialization.Encoding.PEM) + intermediate.public_bytes(serialization.Encoding.PEM)
    )
    write_key(server_key, leaf_key)

    client_ca_name, client_ca_key = cert_name('Client CA'), private_key()
    client_ca = (
        cert_builder(client_ca_name, client_ca_name, client_ca_key)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(client_ca_key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / 'client.pem', tmp_path / 'client.key'

    def install_client_credentials(identity):
        key = private_key()
        cert = (
            cert_builder(cert_name(identity), client_ca_name, key)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(client_ca_key, hashes.SHA256())
        )
        next_cert, next_key = tmp_path / 'next.pem', tmp_path / 'next.key'
        write_cert(next_cert, cert)
        write_key(next_key, key)
        next_cert.replace(cert_file)
        next_key.replace(key_file)

    client_identities = []

    class APIHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            client_identities.append(self.connection.getpeercert()['subject'][0][0][1])
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"items": []}')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), APIHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(server_cert, server_key)
    context.load_verify_locations(cadata=client_ca.public_bytes(serialization.Encoding.PEM).decode())
    context.verify_mode = ssl.CERT_REQUIRED
    server.socket = context.wrap_socket(server.socket, server_side=True)
    config = {
        'current-context': 'synthetic',
        'contexts': [{'name': 'synthetic', 'context': {'cluster': 'api', 'user': 'account'}}],
        'clusters': [
            {
                'name': 'api',
                'cluster': {
                    'server': f'https://127.0.0.1:{server.server_port}',
                    'tls-server-name': 'localhost',
                    'certificate-authority': str(ca_file),
                },
            }
        ],
        'users': [{'name': 'account', 'user': {'client-certificate': str(cert_file), 'client-key': str(key_file)}}],
    }
    monkeypatch.setenv('no_proxy', '127.0.0.1')
    install_client_credentials('first')
    create_client = mocker.spy(kube_client, 'create_http_client')
    with run_server(server), KubernetesClient(kubeconfig=config) as client:
        assert client.list('pods') == []
        assert client.list('pods') == []
        assert create_client.call_count == 1
        install_client_credentials('rotated')
        assert client.list('pods') == []
        assert client_identities == ['first', 'first', 'rotated']
        assert create_client.call_count == 2
        key_file.write_text('not a private key')
        with pytest.raises(KubernetesConfigError, match='TLS client certificate or key'):
            client.list('pods')
        key_file.unlink()
        with pytest.raises(KubernetesConfigError, match='TLS'):
            client.list('pods')
    assert client_identities == ['first', 'first', 'rotated']
    assert create_client.call_count == 3


@pytest.mark.parametrize('in_cluster', [False, True], ids=['kubeconfig', 'service-account'])
def test_kubernetes_reloads_rotated_api_ca(tmp_path, monkeypatch, mocker, in_cluster):
    def make_server_context(label):
        root, intermediate, leaf, leaf_key = build_chain('http://127.0.0.1:1/unused')
        chain, key = tmp_path / f'{label}.pem', tmp_path / f'{label}.key'
        chain.write_bytes(
            leaf.public_bytes(serialization.Encoding.PEM) + intermediate.public_bytes(serialization.Encoding.PEM)
        )
        write_key(key, leaf_key)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(chain, key)
        return root, context

    initial_root, listener_context = make_server_context('initial')
    rotated_root, rotated_context = make_server_context('rotated')
    active_context = listener_context

    def select_context(connection, name, initial_context):
        connection.context = active_context

    listener_context.set_servername_callback(select_context)
    server = ThreadingHTTPServer(('127.0.0.1', 0), RecordingHandler)
    server.headers = []
    server.body = b'{"items": []}'
    server.socket = listener_context.wrap_socket(server.socket, server_side=True)
    ca_file = tmp_path / 'ca.crt'
    write_cert(ca_file, initial_root)
    monkeypatch.setenv('no_proxy', 'localhost,127.0.0.1')
    if in_cluster:
        monkeypatch.setenv('KUBERNETES_SERVICE_HOST', 'localhost')
        monkeypatch.setenv('KUBERNETES_SERVICE_PORT', str(server.server_port))
        monkeypatch.setattr(kube_client, 'SERVICE_ACCOUNT_DIR', tmp_path)
        (tmp_path / 'token').write_text('synthetic-token')
        options = {}
    else:
        config = {
            'current-context': 'synthetic',
            'contexts': [{'name': 'synthetic', 'context': {'cluster': 'api'}}],
            'clusters': [
                {
                    'name': 'api',
                    'cluster': {
                        'server': f'https://127.0.0.1:{server.server_port}',
                        'tls-server-name': 'localhost',
                        'certificate-authority': str(ca_file),
                    },
                }
            ],
        }
        options = {'kubeconfig': config}
    create_client = mocker.spy(kube_client, 'create_http_client')
    with run_server(server), KubernetesClient(**options) as client:
        assert client.list('pods') == []
        assert client.list('pods') == []
        assert create_client.call_count == 1
        pending = tmp_path / 'next-ca.crt'
        write_cert(pending, rotated_root)
        pending.replace(ca_file)
        active_context = rotated_context
        assert client.list('pods') == []
        assert create_client.call_count == 2
        ca_file.unlink()
        with pytest.raises(KubernetesConfigError, match='TLS'):
            client.list('pods')
    assert len(server.headers) == 3


def test_kubernetes_exec_replaces_invalid_certificate_without_expiry(fake_http, mocker, caplog):
    key = private_key()
    name = cert_name('Synthetic exec client')
    cert = cert_builder(name, name, key).sign(key, hashes.SHA256())
    valid_pair = {
        'clientCertificateData': cert.public_bytes(serialization.Encoding.PEM).decode(),
        'clientKeyData': key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
    }
    version = 'client.authentication.k8s.io/v1'
    credentials = iter([{'clientCertificateData': 'malformed-fixture', 'clientKeyData': 'malformed-key'}, valid_pair])

    def issue(args, **kwargs):
        payload = {'kind': 'ExecCredential', 'apiVersion': version, 'status': next(credentials)}
        return subprocess.CompletedProcess(args, 0, json.dumps(payload))

    plugin = mocker.patch.object(subprocess, 'run', side_effect=issue)
    transport = mocker.patch.object(kube_client, 'create_http_client', return_value=fake_http)
    config = {
        'current-context': 'synthetic',
        'contexts': [{'name': 'synthetic', 'context': {'cluster': 'api', 'user': 'account'}}],
        'clusters': [{'name': 'api', 'cluster': {'server': 'https://cluster.example.test'}}],
        'users': [{'name': 'account', 'user': {'exec': {'apiVersion': version, 'command': 'test-plugin'}}}],
    }
    fake_http.register_response(
        'GET', 'https://cluster.example.test/api/v1/pods', FakeHTTPResponse(json_result={'items': []})
    )
    with KubernetesClient(kubeconfig=config) as client:
        with pytest.raises(KubernetesConfigError, match='Cannot load Kubernetes client TLS credentials') as error:
            client.list('pods')
        assert not fake_http.requests
        transport.assert_not_called()
        assert plugin.call_count == 1
        assert 'malformed' not in str(error.value) + caplog.text
        assert client.list('pods') == []
    assert plugin.call_count == 2
    assert len(fake_http.requests) == 1


@pytest.mark.parametrize('inline', [False, True], ids=['paths', 'inline-data'])
@pytest.mark.parametrize('encrypted', [False, True], ids=['malformed', 'encrypted'])
def test_kubernetes_static_key_loading_does_not_prompt(tmp_path, monkeypatch, mocker, inline, encrypted):
    key = private_key()
    name = cert_name('Synthetic encrypted key')
    cert = cert_builder(name, name, key).sign(key, hashes.SHA256())
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b'test-only-passphrase'),
    )
    if not encrypted:
        key_pem = b'not-a-key-with-test-private-data'
    if inline:
        user = {
            'client-certificate-data': base64.b64encode(cert_pem).decode(),
            'client-key-data': base64.b64encode(key_pem).decode(),
        }
    else:
        cert_path, key_path = tmp_path / 'client.pem', tmp_path / 'client.key'
        cert_path.write_bytes(cert_pem)
        key_path.write_bytes(key_pem)
        user = {'client-certificate': str(cert_path), 'client-key': str(key_path)}
    config = {
        'current-context': 'synthetic',
        'contexts': [{'name': 'synthetic', 'context': {'cluster': 'api', 'user': 'account'}}],
        'clusters': [{'name': 'api', 'cluster': {'server': 'https://cluster.example.test'}}],
        'users': [{'name': 'account', 'user': user}],
    }
    load_cert_chain = ssl.SSLContext.load_cert_chain

    def load_without_prompt(context, certfile, keyfile=None, password=None):
        assert password == '', 'do not call OpenSSL without an explicit password'
        return load_cert_chain(context, certfile, keyfile, password)

    monkeypatch.setattr(ssl.SSLContext, 'load_cert_chain', load_without_prompt)
    request = mocker.patch('requests.Session.get')
    with (
        KubernetesClient(kubeconfig=config) as client,
        pytest.raises(KubernetesConfigError, match='TLS client certificate or key') as exc,
    ):
        client.list('pods')
    assert 'test-private-data' not in str(exc.value)
    request.assert_not_called()


def test_kubernetes_exec_uses_leaf_expiry_if_plugin_omits_timestamp(fake_http, monkeypatch, mocker):
    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    now = start.timestamp()
    monkeypatch.setattr('time.time', lambda: now)

    def credential(identity, ttl):
        key = private_key()
        name = cert_name(identity)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start - datetime.timedelta(seconds=60))
            .not_valid_after(start + datetime.timedelta(seconds=ttl))
            .sign(key, hashes.SHA256())
        )
        return {
            'clientCertificateData': cert.public_bytes(serialization.Encoding.PEM).decode(),
            'clientKeyData': key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ).decode(),
        }

    pairs = iter([credential('short', 60), credential('renewed', 3600)])
    version = 'client.authentication.k8s.io/v1'

    def issue(args, **kwargs):
        result = {'kind': 'ExecCredential', 'apiVersion': version, 'status': next(pairs)}
        return subprocess.CompletedProcess(args, 0, json.dumps(result))

    plugin = mocker.patch.object(subprocess, 'run', side_effect=issue)
    mocker.patch.object(kube_client, 'create_http_client', return_value=fake_http)
    config = {
        'current-context': 'synthetic',
        'contexts': [{'name': 'synthetic', 'context': {'cluster': 'api', 'user': 'account'}}],
        'clusters': [{'name': 'api', 'cluster': {'server': 'https://cluster.example.test'}}],
        'users': [{'name': 'account', 'user': {'exec': {'apiVersion': version, 'command': 'test-plugin'}}}],
    }
    fake_http.register_response(
        'GET', 'https://cluster.example.test/api/v1/pods', FakeHTTPResponse(json_result={'items': []})
    )
    with KubernetesClient(kubeconfig=config) as client:
        assert client.list('pods') == []
        now += 59
        assert client.list('pods') == []
        assert plugin.call_count == 1
        now += 1
        assert client.list('pods') == []
        assert client.list('pods') == []
    assert plugin.call_count == 2


class TestAIAChasing:
    @pytest.mark.skip(reason="expired certified, reactivate test when certified valid again")
    def test_incomplete_chain(self):
        # Protocol 1.2 is allowed by default
        http = RequestsWrapper({}, {})
        http.get("https://incomplete-chain.badssl.com/")

    def test_cant_allow_unknown_protocol(self, caplog):
        with caplog.at_level(logging.WARNING):
            RequestsWrapper({'tls_protocols_allowed': ['unknown']}, {})
            assert "Unknown protocol `unknown` configured, ignoring it." in caplog.text
        caplog.clear()

    @pytest.mark.skip(reason="expired certified, reactivate test when certified valid again")
    def test_protocol_allowed(self):
        http = RequestsWrapper({'tls_protocols_allowed': ['TLSv1.2']}, {})
        http.get("https://incomplete-chain.badssl.com/")

    def test_protocol_not_allowed(self, caplog):
        http = RequestsWrapper({'tls_protocols_allowed': ['TLSv1.1']}, {})
        with caplog.at_level(logging.ERROR), pytest.raises(Exception):
            http.get("https://incomplete-chain.badssl.com/")
            assert "Protocol version `TLSv1.2` not in the allowed list ['TLSv1.1']" in caplog.text

    @pytest.mark.parametrize(
        "port",
        [
            pytest.param(443, id="443 default https port"),
            pytest.param(444, id="444 non-default https port"),
        ],
    )
    def test_fetch_intermediate_certs(self, port):
        instance = {
            'auth_token': {
                'reader': {'type': 'oauth', 'url': 'foo', 'client_id': 'bar', 'client_secret': 'baz'},
                'writer': {'type': 'header', 'name': 'Authorization', 'value': 'Bearer <TOKEN>'},
            }
        }
        http = RequestsWrapper(instance, {})

        with mock.patch('datadog_checks.base.utils.http.create_socket_connection') as mock_create_socket_connection:
            with mock.patch('datadog_checks.base.utils.http.RequestsWrapper.handle_auth_token'):
                with pytest.raises(SSLError):
                    with mock.patch('requests.Session.get', side_effect=SSLError):
                        http.get('https://localhost:{}'.format(port))

        mock_create_socket_connection.assert_called_with('localhost', port)

    @pytest.mark.parametrize(('backend', 'request_ca'), [('requests', False), ('httpx2', False), ('httpx2', True)])
    def test_aia_chasing_fetches_issuer_without_configured_auth_headers(
        self, tmp_path, monkeypatch, backend, request_ca
    ):
        if backend == 'httpx2':

            def fail_requests_transport(*args: object, **kwargs: object) -> None:
                pytest.fail('AIA recovery used the Requests transport')

            monkeypatch.setattr(HTTPAdapter, 'send', fail_requests_transport)

        issuer_server = ThreadingHTTPServer(('127.0.0.1', 0), RecordingHandler)
        issuer_server.headers = []
        issuer_server.body = b''

        with run_server(issuer_server):
            aia_uri = 'http://127.0.0.1:{}/ca.der'.format(issuer_server.server_port)
            root, intermediate, leaf, leaf_key = build_chain(aia_uri)
            issuer_server.body = intermediate.public_bytes(serialization.Encoding.DER)

            root_path = tmp_path / 'root.pem'
            leaf_path = tmp_path / 'leaf.pem'
            key_path = tmp_path / 'leaf.key'
            write_cert(root_path, root)
            write_cert(leaf_path, leaf)
            write_key(key_path, leaf_key)

            service_server = ThreadingHTTPServer(('127.0.0.1', 0), RecordingHandler)
            service_server.headers = []
            service_server.body = b'ok'
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(str(leaf_path), str(key_path))
            service_server.socket = context.wrap_socket(service_server.socket, server_side=True)

            error = None
            response = None
            with run_server(service_server):
                instance = {'headers': {'Authorization': 'Bearer token'}, 'skip_proxy': True}
                if not request_ca:
                    instance['tls_ca_cert'] = str(root_path)
                http = create_http_client(instance, {}, agnostic=True, backend=backend)
                options = {'verify': str(root_path)} if request_ca else {}
                try:
                    response = http.get('https://localhost:{}'.format(service_server.server_port), **options)
                except Exception as e:
                    error = e
                finally:
                    http.close()

        if error:
            raise error
        assert issuer_server.headers
        assert all('Authorization' not in headers for headers in issuer_server.headers)
        assert response.status_code == 200

    def test_load_intermediate_certs_uses_sanitized_tls_settings(self):
        http = RequestsWrapper(
            {
                'headers': {'Authorization': 'Bearer token'},
                'tls_ca_cert': '/path/to/ca.pem',
                'tls_cert': '/path/to/client.crt',
                'tls_ciphers': 'ECDHE-ECDSA-AES256-GCM-SHA384',
                'tls_private_key': '/path/to/client.key',
                'tls_protocols_allowed': ['TLSv1.2'],
                'tls_validate_hostname': False,
                'proxy': {'http': 'http://proxy:3128'},
            },
            {},
        )
        session = mock.MagicMock()
        session.get.return_value = aia_response(build_cert())

        with mock.patch.object(http_module, 'create_http_client', return_value=session) as factory:
            http.load_intermediate_certs(build_cert('https://issuer.test/ca.der'), [])

        factory.assert_called_once()
        assert factory.call_args.args[0] == {
            'tls_ca_cert': '/path/to/ca.pem',
            'tls_ciphers': 'ECDHE-ECDSA-AES256-GCM-SHA384',
            'tls_protocols_allowed': ['TLSv1.2'],
            'tls_validate_hostname': False,
            'tls_verify': True,
        }

    def test_load_intermediate_certs_rejects_non_http_scheme(self):
        http = RequestsWrapper({}, {})
        certs = []
        session = mock.MagicMock()

        with mock.patch.object(http_module, 'create_http_client', return_value=session) as factory:
            http.load_intermediate_certs(build_cert('unix:///var/run/docker.sock'), certs)

        factory.assert_not_called()
        session.get.assert_not_called()
        assert certs == []

    def test_load_intermediate_certs_rejects_non_http_redirect(self):
        http = RequestsWrapper({}, {})
        certs = []
        response = aia_response(b'')
        response.status_code = 302
        response.headers = {'location': 'unix://%2Fvar%2Frun%2Fdocker.sock/info'}
        session = mock.MagicMock()
        session.get.return_value = response

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('https://issuer.test/ca.der'), certs)

        session.get.assert_called_once_with('https://issuer.test/ca.der', **AIA_GET_KWARGS)
        response.close.assert_called_once_with()
        assert certs == []

    @pytest.mark.parametrize(
        'location',
        [
            pytest.param('', id='empty'),
            pytest.param('/caf\u00c3\u00a9.der', id='non-ascii'),
            pytest.param('/first.der, /second.der', id='duplicate'),
        ],
    )
    def test_load_intermediate_certs_rejects_invalid_redirect(self, location: str):
        http = RequestsWrapper({}, {})
        certs = []
        response = aia_response(b'')
        response.status_code = 302
        response.headers = {'location': location}
        session = mock.MagicMock()
        session.get.return_value = response

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('https://issuer.test/ca.der'), certs)

        session.get.assert_called_once_with('https://issuer.test/ca.der', **AIA_GET_KWARGS)
        response.close.assert_called_once_with()
        assert certs == []

    def test_load_intermediate_certs_skips_redirect_when_disabled(self):
        http = RequestsWrapper({'allow_redirects': False}, {})
        certs = []
        response = aia_response(build_cert())
        response.status_code = 302
        response.headers = {'location': '/intermediate.der'}
        session = mock.MagicMock()
        session.get.return_value = response

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('https://issuer.test/ca.der'), certs)

        session.get.assert_called_once_with('https://issuer.test/ca.der', **AIA_GET_KWARGS)
        response.iter_content.assert_not_called()
        response.close.assert_called_once_with()
        assert certs == []

    def test_load_intermediate_certs_rejects_eleventh_redirect(self):
        http = RequestsWrapper({}, {})
        certs = []
        response = aia_response(b'')
        response.status_code = 302
        response.headers = {'location': '/next.der'}
        session = mock.MagicMock()
        session.get.return_value = response

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('https://issuer.test/ca.der'), certs)

        assert session.get.call_count == 11
        assert response.close.call_count == 11
        assert certs == []

    def test_load_intermediate_certs_follows_safe_redirect(self):
        http = RequestsWrapper({}, {})
        certs = []
        redirect = aia_response(b'')
        redirect.status_code = 302
        redirect.headers = {'location': '/intermediate.der'}
        certificate = aia_response(build_cert())
        session = mock.MagicMock()
        session.get.side_effect = [redirect, certificate]

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('https://issuer.test/ca.der'), certs)

        assert session.get.call_args_list == [
            mock.call('https://issuer.test/ca.der', **AIA_GET_KWARGS),
            mock.call('https://issuer.test/intermediate.der', **AIA_GET_KWARGS),
        ]
        redirect.close.assert_called_once_with()
        certificate.close.assert_called_once_with()
        assert len(certs) == 1

    def test_load_intermediate_certs_forwards_request_options(self):
        http = RequestsWrapper({'proxy': {'https': 'http://proxy:3128'}}, {})
        session = mock.MagicMock()
        session.get.return_value = aia_response(build_cert())

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('https://issuer.test/ca.der'), [])

        session.get.assert_called_once_with(
            'https://issuer.test/ca.der', **{**AIA_GET_KWARGS, 'proxies': {'https': 'http://proxy:3128'}}
        )

    def test_load_intermediate_certs_allows_private_address(self):
        http = RequestsWrapper({}, {})
        certs = []
        session = mock.MagicMock()
        session.get.return_value = aia_response(build_cert())

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('http://10.0.0.5/ca.der'), certs)

        session.get.assert_called_once_with('http://10.0.0.5/ca.der', **AIA_GET_KWARGS)
        assert len(certs) == 1

    def test_load_intermediate_certs_stops_and_closes_oversized_stream(self):
        http = RequestsWrapper({}, {})
        certs = []
        chunks_read = []

        def content_chunks():
            for chunk_number in range(100):
                chunks_read.append(chunk_number)
                yield b'x' * 8192

        response = aia_response(b'')
        response.iter_content.return_value = content_chunks()
        session = mock.MagicMock()
        session.get.return_value = response

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('https://issuer.test/ca.der'), certs)

        session.get.assert_called_once_with('https://issuer.test/ca.der', **AIA_GET_KWARGS)
        assert len(chunks_read) == 9
        response.close.assert_called_once_with()
        assert certs == []

    def test_fetched_intermediate_pem_loads_into_ssl_context(self):
        from datadog_checks.base.utils.tls import create_ssl_context

        pem = http_module._der_to_pem(build_cert())
        # PEM output of fetched intermediates must be consumable as `tls_intermediate_ca_certs`.
        create_ssl_context({'tls_verify': True, 'tls_intermediate_ca_certs': (pem,)})

    def test_load_intermediate_certs_skips_unparseable_cert_body(self):
        http = RequestsWrapper({}, {})
        certs = []
        session = mock.MagicMock()
        session.get.return_value = aia_response(b'not a certificate')

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('http://issuer.test/ca.der'), certs)

        assert certs == []

    @pytest.mark.parametrize('status_code', [300, 304])
    def test_load_intermediate_certs_skips_non_success_response(self, status_code: int):
        http = RequestsWrapper({}, {})
        certs = []
        response = aia_response(build_cert())
        response.status_code = status_code
        session = mock.MagicMock()
        session.get.return_value = response

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('http://issuer.test/ca.der'), certs)

        response.iter_content.assert_not_called()
        response.close.assert_called_once_with()
        assert certs == []

    def test_load_intermediate_certs_skips_http_error_response(self):
        http = RequestsWrapper({}, {})
        certs = []
        response = FakeHTTPResponse(status_code=404, content=build_cert())
        session = mock.Mock()
        session.get.return_value = response

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(build_cert('https://issuer.test/ca.der'), certs)

        # Non-TLS errors must not trigger the no-verify fallback.
        session.get.assert_called_once()
        session.close.assert_called_once_with()
        assert response.closed
        assert certs == []

    def test_legacy_aia_chase_retries_neutral_tls_error_and_follows_redirect(self):
        http = RequestsWrapper({}, {})
        redirect = FakeHTTPResponse(status_code=302, headers={'Location': '/intermediate.der'})
        issuer = build_cert()
        response = FakeHTTPResponse(content=issuer)
        verified, fallback = mock.Mock(), mock.Mock()
        verified.get.side_effect = HTTPClientSSLError('TLS handshake failed')
        fallback.get.side_effect = [redirect, response]
        certs = []

        with mock.patch.object(http_module, 'create_http_client', side_effect=[verified, fallback]) as factory:
            http.load_intermediate_certs(build_cert('https://issuer.test/ca.der'), certs)

        assert [call.args[0]['tls_verify'] for call in factory.call_args_list] == [True, False]
        assert all(call.kwargs['agnostic'] for call in factory.call_args_list)
        verified.get.assert_called_once_with('https://issuer.test/ca.der', **AIA_GET_KWARGS)
        assert fallback.get.call_args_list == [
            mock.call('https://issuer.test/ca.der', **AIA_GET_KWARGS),
            mock.call('https://issuer.test/intermediate.der', **AIA_GET_KWARGS),
        ]
        assert certs == [http_module._der_to_pem(issuer)]
        assert redirect.closed and response.closed
        verified.close.assert_called_once_with()
        fallback.close.assert_called_once_with()

    def test_aia_download_does_not_fetch_download_servers_issuer(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv('no_proxy', 'localhost,127.0.0.1')
        monkeypatch.setitem(http_module.datadog_agent._config, 'proxy', {})

        nested = ThreadingHTTPServer(('127.0.0.1', 0), RecordingHandler)
        nested.headers = []
        _, intermediate, leaf, key = build_chain(f'http://127.0.0.1:{nested.server_port}/issuer.der')
        nested.body = intermediate.public_bytes(serialization.Encoding.DER)
        write_cert(tmp_path / 'leaf.pem', leaf)
        write_key(tmp_path / 'leaf.key', key)

        server = ThreadingHTTPServer(('127.0.0.1', 0), RecordingHandler)
        server.headers = []
        server.body = build_cert()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(tmp_path / 'leaf.pem', tmp_path / 'leaf.key')
        server.socket = context.wrap_socket(server.socket, server_side=True)

        logger = logging.getLogger(__name__ + '.aia_download')
        with run_server(nested), run_server(server), caplog.at_level(logging.DEBUG, logger=logger.name):
            result = http_module.fetch_intermediate_cert(f'https://localhost:{server.server_port}/ca.der', logger)

        assert result == server.body and len(server.headers) == 1 and not nested.headers, (
            f'Issuer GETs: {len(server.headers)}; nested GETs: {len(nested.headers)}.\n{caplog.text[-2000:]}'
        )

    def test_load_intermediate_certs_stops_at_max_depth(self):
        http = RequestsWrapper({}, {})
        certs = []
        session = mock.MagicMock()
        session.get.side_effect = [
            aia_response(
                build_cert(
                    'http://issuer.test/{}.der'.format(i),
                    common_name='issuer-{}'.format(i),
                    issuer_name='issuer-{}'.format(i + 1),
                )
            )
            for i in range(10)
        ]

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(
                build_cert('http://issuer.test/start.der', common_name='leaf', issuer_name='issuer-0'), certs
            )

        assert session.get.call_count == http_module.DEFAULT_AIA_CHASING_MAX_DEPTH
        assert len(certs) == http_module.DEFAULT_AIA_CHASING_MAX_DEPTH

    def test_load_intermediate_certs_stops_on_cert_cycle(self):
        http = RequestsWrapper({}, {})
        cert = build_cert('http://issuer.test/ca.der')
        certs = []
        session = mock.MagicMock()
        session.get.return_value = aia_response(cert)

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(cert, certs)

        session.get.assert_called_once_with('http://issuer.test/ca.der', **AIA_GET_KWARGS)
        assert len(certs) == 1

    def test_load_intermediate_certs_recurses(self):
        http = RequestsWrapper({}, {})
        certs = []
        session = mock.MagicMock()
        session.get.side_effect = [
            aia_response(build_cert('http://issuer.test/root.der', common_name='intermediate', issuer_name='root')),
            aia_response(build_cert(common_name='root')),
        ]

        with mock.patch.object(http_module, 'create_http_client', return_value=session):
            http.load_intermediate_certs(
                build_cert('http://issuer.test/intermediate.der', common_name='leaf', issuer_name='intermediate'), certs
            )

        assert session.get.call_args_list == [
            mock.call('http://issuer.test/intermediate.der', **AIA_GET_KWARGS),
            mock.call('http://issuer.test/root.der', **AIA_GET_KWARGS),
        ]
        assert len(certs) == 2

    def test_aia_chasing_retry_still_fails_logs_clearly(self, caplog):
        """If AIA chasing recovers a cert but the chain is still incomplete, the failure should be obvious."""
        http = RequestsWrapper({}, {})
        with (
            mock.patch.object(RequestsWrapper, 'fetch_intermediate_certs', return_value=['fake-pem-cert']),
            mock.patch.object(RequestsWrapper, '_mount_https_adapter'),
            mock.patch('requests.Session.get', side_effect=SSLError('cert verify failed')),
            caplog.at_level(logging.DEBUG),
        ):
            with pytest.raises(SSLError):
                http.get('https://localhost:8443/')

        assert 'AIA chasing: request to `https://localhost:8443/` failed with an SSLError' in caplog.text
        assert 'AIA chasing: recovered 1 intermediate certificate(s)' in caplog.text
        assert 'AIA chasing: request to `https://localhost:8443/` still failed after mounting' in caplog.text

    def test_fetch_intermediate_certs_tls_ciphers(self):
        """Test that fetch_intermediate_certs uses the correct ciphers."""
        instance = {'tls_verify': True, 'tls_ciphers': TEST_CIPHERS[0]}
        init_config = {}

        with mock.patch('datadog_checks.base.utils.http.create_socket_connection') as mock_create_socket_connection:
            mock_socket = mock.MagicMock()
            mock_create_socket_connection.return_value = mock_socket

            with mock.patch('datadog_checks.base.utils.tls.ssl.SSLContext') as mock_ssl_context_class:
                mock_context = mock.MagicMock()
                mock_ssl_context_class.return_value = mock_context

                # Mock the wrapped socket to avoid actual SSL operations
                mock_wrapped_socket = mock.MagicMock()
                mock_context.wrap_socket.return_value.__enter__.return_value = mock_wrapped_socket
                mock_wrapped_socket.getpeercert.return_value = b'fake_cert_data'
                mock_wrapped_socket.version.return_value = 'TLSv1.3'

                # Mock the certificate loading to avoid cryptography operations
                with mock.patch('datadog_checks.base.utils.http.RequestsWrapper.load_intermediate_certs'):
                    http = RequestsWrapper(instance, init_config)
                    assert http.session.verify is True  # The session attribute instantiates the SSLContext
                    mock_context.set_ciphers.assert_called_once_with(instance['tls_ciphers'])
                    http.fetch_intermediate_certs('example.com', 443)
                    # Assert set_ciphers called a second time after fetch_intermediate_certs
                    assert mock_context.set_ciphers.call_count == 2
                    assert mock_context.set_ciphers.call_args_list[1][0][0] == instance['tls_ciphers']

    def test_intermediate_certs_loaded(self):
        """Test that intermediate certs are loaded correctly."""
        instance = {'tls_verify': True, 'tls_intermediate_ca_certs': ('some_cert', 'another_cert')}
        init_config = {}
        with mock.patch('requests.Session.get'):
            with mock.patch('ssl.SSLContext.load_verify_locations') as mock_load_verify_locations:
                http = RequestsWrapper(instance, init_config)
                assert http.session.verify is True  # The session attribute instantiates the SSLContext
                assert mock_load_verify_locations.call_count >= 1
                all_calls = mock_load_verify_locations.mock_calls
                # Assert that the last call contains the intermediate CA certs
                assert all_calls[-1].kwargs["cadata"] == "\n".join(instance['tls_intermediate_ca_certs'])

    def test_load_intermediate_certs_converts_der_to_pem(self):
        """CA Issuers URIs serve DER-encoded certs; they must be converted to PEM before being stored."""
        issuer_der = _generate_self_signed_der_cert()
        leaf_der = _generate_self_signed_der_cert(aia_uri='http://ca.example.com/issuer.crt')

        http = RequestsWrapper({}, {})
        with mock.patch('datadog_checks.base.utils.http.fetch_intermediate_cert', return_value=issuer_der):
            certs = []
            http.load_intermediate_certs(leaf_der, certs)

        assert len(certs) == 1
        pem_cert = certs[0]
        assert isinstance(pem_cert, str)
        assert pem_cert.startswith('-----BEGIN CERTIFICATE-----')
        roundtrip_der = x509.load_pem_x509_certificate(pem_cert.encode('ascii')).public_bytes(
            serialization.Encoding.DER
        )
        assert roundtrip_der == issuer_der

    def test_load_intermediate_certs_falls_back_to_pem(self):
        """DER is the RFC 5280 convention for CA Issuers responses, but some issuers serve PEM directly."""
        issuer_der = _generate_self_signed_der_cert()
        issuer_pem = x509.load_der_x509_certificate(issuer_der).public_bytes(serialization.Encoding.PEM)
        leaf_der = _generate_self_signed_der_cert(aia_uri='http://ca.example.com/issuer.crt')

        http = RequestsWrapper({}, {})
        with mock.patch('datadog_checks.base.utils.http.fetch_intermediate_cert', return_value=issuer_pem):
            certs = []
            http.load_intermediate_certs(leaf_der, certs)

        assert len(certs) == 1
        pem_cert = certs[0]
        assert isinstance(pem_cert, str)
        roundtrip_der = x509.load_pem_x509_certificate(pem_cert.encode('ascii')).public_bytes(
            serialization.Encoding.DER
        )
        assert roundtrip_der == issuer_der

    def test_load_intermediate_certs_handles_multi_cert_bundle(self):
        """A CA Issuers URI may serve a PEM bundle (e.g. intermediate + its own root) in one response."""
        root_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        root_cert, _ = _generate_cert('root', 'root', root_key)  # self-signed, no AIA extension
        intermediate_cert, intermediate_key = _generate_cert('intermediate', 'root', root_key)
        leaf_cert, _ = _generate_cert(
            'localhost', 'intermediate', intermediate_key, aia_uri='http://ca.example.com/bundle.pem'
        )

        bundle_pem = intermediate_cert.public_bytes(serialization.Encoding.PEM) + root_cert.public_bytes(
            serialization.Encoding.PEM
        )

        http = RequestsWrapper({}, {})
        with mock.patch(
            'datadog_checks.base.utils.http.fetch_intermediate_cert', return_value=bundle_pem
        ) as mock_fetch:
            certs = []
            http.load_intermediate_certs(leaf_cert.public_bytes(serialization.Encoding.DER), certs)

        # Both certs in the bundle are recorded...
        assert len(certs) == 2
        loaded_subjects = {x509.load_pem_x509_certificate(pem.encode('ascii')).subject for pem in certs}
        assert loaded_subjects == {intermediate_cert.subject, root_cert.subject}

        # ...but only one network fetch happened: the root is self-signed and its subject was already
        # known once the bundle was parsed, so AIA chasing didn't need to look any further for it.
        mock_fetch.assert_called_once()

    def test_load_x509_certificates_reports_both_failure_reasons(self):
        """If data is neither valid DER nor PEM, the error should say why each parse attempt failed."""
        garbage = b'<html><body>404 not found</body></html>'

        with pytest.raises(ValueError) as exc_info:
            load_x509_certificates(garbage)

        message = str(exc_info.value)
        assert 'not valid DER' in message
        assert 'PEM' in message
        assert repr(garbage[:32]) in message


class TestSSLContext:
    def test_default_tls_ciphers(self):
        """Test that default TLS ciphers are applied when none are specified."""
        instance = {'tls_verify': True}
        init_config = {}

        # Mock the SSLContext creation
        with mock.patch.object(ssl.SSLContext, 'set_ciphers') as mock_set_ciphers:
            http = RequestsWrapper(instance, init_config)
            http.get('https://example.com')

            # Verify that the default ciphers are set
            assert mock_set_ciphers.call_count == 1
            assert mock_set_ciphers.call_args[0][0] == 'ALL'


class TestSSLContextAdapter:
    def test_adapter_caching(self):
        """SSLContextAdapter should be recovered from cache when possible."""

        with mock.patch('requests.Session.get'):
            with mock.patch('datadog_checks.base.utils.requests_adapter.create_ssl_context') as mock_create_ssl_context:
                http = RequestsWrapper({'persist_connections': True, 'tls_verify': True}, {})
                # Verify that the adapter is created and cached
                default_config_key = TlsConfig(**http.tls_config)
                adapter = http.session.get_adapter('https://example.com')
                assert http._https_adapters == {default_config_key: adapter}
                mock_create_ssl_context.assert_called_once_with(http.tls_config, client_cert_error=None)

                # Verify that the cached adapter is reused for the same TLS config
                http.get('https://example.com')

                assert http._https_adapters == {default_config_key: adapter}
                assert http.session.get_adapter('https://example.com') is adapter
                mock_create_ssl_context.assert_called_once_with(http.tls_config, client_cert_error=None)

    def test_adapter_caching_new_adapter(self):
        """A new SSLContextAdapter should be created when a new TLS config is requested."""

        with mock.patch('requests.Session.get'):
            with mock.patch('datadog_checks.base.utils.requests_adapter.create_ssl_context') as mock_create_ssl_context:
                http = RequestsWrapper({'persist_connections': True, 'tls_verify': True}, {})
                # Verify that the adapter is created and cached for the default TLS config
                default_config_key = TlsConfig(**http.tls_config)
                adapter = http.session.get_adapter('https://example.com')
                assert http._https_adapters == {default_config_key: adapter}
                mock_create_ssl_context.assert_called_once_with(http.tls_config, client_cert_error=None)

                # Verify that a new adapter is created for a different TLS config
                http.get('https://example.com', verify=False)

                new_config = http.tls_config.copy()
                new_config.update({'tls_verify': False})
                new_config_key = TlsConfig(**new_config)
                new_adapter = http.session.get_adapter('https://example.com')
                assert new_adapter is not adapter
                mock_create_ssl_context.assert_called_with(new_config, client_cert_error=None)
                assert http._https_adapters == {default_config_key: adapter, new_config_key: new_adapter}
                # Verify that no more adapters are created for the same configs
                http.get('https://example.com', verify=False)
                http.get('https://example.com', verify=True)

                assert http._https_adapters == {default_config_key: adapter, new_config_key: new_adapter}

    def test_close_releases_adapter_used_without_a_persistent_session(self):
        """close() should release pooled connections when no persistent session was ever created."""

        with mock.patch('requests.Session.get'):
            http = RequestsWrapper({'tls_verify': True}, {})
            http.get('https://example.com', persist=False)

            (adapter,) = http._https_adapters.values()
            adapter.poolmanager.connection_from_url('https://example.com')
            assert len(adapter.poolmanager.pools) == 1

            http.close()

            assert len(adapter.poolmanager.pools) == 0

    def test_close_releases_adapter_displaced_by_another_tls_config(self):
        """close() should release pooled connections held by adapters no longer mounted on the session."""

        with mock.patch('requests.Session.get'):
            http = RequestsWrapper({'persist_connections': True, 'tls_verify': True}, {})
            http.get('https://example.com', verify=True)
            http.get('https://example.com', verify=False)

            adapters = list(http._https_adapters.values())
            assert len(adapters) == 2
            for adapter in adapters:
                adapter.poolmanager.connection_from_url('https://example.com')

            http.close()

            assert [len(adapter.poolmanager.pools) for adapter in adapters] == [0, 0]
