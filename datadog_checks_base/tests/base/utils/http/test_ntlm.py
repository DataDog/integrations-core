# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import ssl
import sys
from base64 import b64decode, b64encode
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from ipaddress import ip_address
from threading import Thread
from typing import TYPE_CHECKING

import pytest
import spnego
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from spnego.channel_bindings import GssChannelBindings
from spnego.exceptions import SpnegoError

from datadog_checks.base.utils.http import create_http_client

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.integration


class NtlmHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    context: spnego.ContextProxy | None = None

    def do_GET(self) -> None:
        if self.path == '/redirect':
            self.send_response(302)
            self.send_header('Location', f'http://localhost:{self.server.server_port}/')
            self.send_header('Content-Length', '0')
            self.end_headers()
        else:
            self._handle_request()

    def do_POST(self) -> None:
        self._handle_request(self.rfile.read(int(self.headers['Content-Length'])))

    def _handle_request(self, body: bytes = b'') -> None:
        if self.path.startswith('http://'):
            status, challenge_header, auth_header = 407, 'Proxy-Authenticate', 'Proxy-Authorization'
        else:
            status, challenge_header, auth_header = 401, 'WWW-Authenticate', 'Authorization'
        authorization = self.headers.get(auth_header)
        if not authorization:
            self.send_response(status)
            self.send_header(challenge_header, 'Basic realm="test", NTLM')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return

        scheme, token = authorization.split(' ', 1)
        assert scheme == 'NTLM'
        if self.context is None:
            # The handler instance is scoped to one socket, like NTLM authentication.
            self.context = spnego.server(
                protocol='ntlm',
                options=spnego.NegotiateOptions.use_ntlm,
                channel_bindings=getattr(self.server, 'channel_bindings', None),
            )
        else:
            assert self.headers.get('Cookie') == 'handshake=active'
        try:
            reply = self.context.step(b64decode(token))
        except SpnegoError:
            self.send_response(status)
            self.send_header(challenge_header, 'NTLM')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return

        if reply is not None:
            self.send_response(status)
            self.send_header(challenge_header, f'ntlm {b64encode(reply).decode("ascii")}')
            self.send_header('Set-Cookie', 'handshake=active; Path=/')
            self.send_header('Content-Length', '0')
            self.end_headers()
        else:
            assert self.context.complete
            payload = self.context.client_principal.encode() + body
            self.send_response(200)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)


@pytest.fixture
def ntlm_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[str]:
    credentials = tmp_path / 'ntlm-users'
    credentials.write_text('DOMAIN:monitor:test-password\n', encoding='utf-8')
    monkeypatch.setenv('NTLM_USER_FILE', str(credentials))
    monkeypatch.setenv('LM_COMPAT_LEVEL', '3')
    monkeypatch.setitem(sys.modules, 'requests_ntlm', None)

    scheme = getattr(request, 'param', 'http')
    with ThreadingHTTPServer(('127.0.0.1', 0), NtlmHandler) as server:
        if scheme == 'https':
            _enable_tls(server, tmp_path)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f'{scheme}://127.0.0.1:{server.server_port}/'
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize(
    'auth_config, password, expected_status',
    [({'auth_type': 'ntlm'}, 'test-password', 200), ({}, 'test-password', 200), ({'auth_type': 'ntlm'}, 'wrong', 401)],
    ids=['explicit', 'legacy', 'wrong-password'],
)
def test_ntlm_authentication(ntlm_server: str, auth_config: dict[str, str], password: str, expected_status: int):
    client = create_http_client(
        {**auth_config, 'ntlm_domain': 'DOMAIN\\monitor', 'password': password, 'skip_proxy': True},
        {},
        agnostic=True,
    )
    try:
        with client.get(ntlm_server) as response:
            assert response.status_code == expected_status
            if expected_status == 200:
                assert response.text == 'DOMAIN\\monitor'
    finally:
        client.close()


@pytest.mark.parametrize('ntlm_server', ['https'], indirect=True)
def test_ntlm_authentication_over_tls(ntlm_server: str, tmp_path: Path):
    client = create_http_client(
        {
            'auth_type': 'ntlm',
            'ntlm_domain': 'DOMAIN\\monitor',
            'password': 'test-password',
            'skip_proxy': True,
            'tls_ca_cert': str(tmp_path / 'server.pem'),
        },
        {},
        agnostic=True,
    )
    body = BytesIO(b'ignored:payload')
    body.seek(len(b'ignored:'))
    try:
        with client.post(ntlm_server, data=body, stream=True) as response:
            assert response.status_code == 200
            assert response.text == 'DOMAIN\\monitorpayload'
    finally:
        client.close()


def test_ntlm_authentication_with_forward_proxy(ntlm_server: str):
    client = create_http_client(
        {
            'auth_type': 'ntlm',
            'ntlm_domain': 'DOMAIN\\monitor',
            'password': 'test-password',
            'proxy': {'http': ntlm_server},
        },
        {},
        agnostic=True,
    )
    client.trust_env = False
    try:
        with client.get('http://test.invalid/') as response:
            assert response.status_code == 200
            assert response.text == 'DOMAIN\\monitor'
    finally:
        client.close()


def test_ntlm_does_not_authenticate_after_cross_origin_redirect(ntlm_server: str):
    client = create_http_client(
        {'auth_type': 'ntlm', 'ntlm_domain': 'DOMAIN\\monitor', 'password': 'test-password', 'skip_proxy': True},
        {},
        agnostic=True,
    )
    try:
        with client.get(f'{ntlm_server}redirect') as response:
            assert response.url.startswith('http://localhost:')
            assert response.status_code == 401
    finally:
        client.close()


def _enable_tls(server: ThreadingHTTPServer, tmp_path: Path) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'localhost')])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address('127.0.0.1'))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / 'server.pem'
    key_path = tmp_path / 'server.key'
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.channel_bindings = GssChannelBindings(
        application_data=b'tls-server-end-point:' + certificate.fingerprint(hashes.SHA256())
    )
