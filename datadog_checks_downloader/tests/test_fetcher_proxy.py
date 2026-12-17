# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import ipaddress
import select
import socket
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from tuf.api.exceptions import DownloadError, DownloadHTTPError
from urllib3.exceptions import MaxRetryError, ResponseError

from datadog_checks.downloader.download_v2 import RetryingUrllib3Fetcher

pytestmark = pytest.mark.offline

CONTENT = b'downloader test response'
PROXY_AUTH = 'Basic dGVzdDp0ZXN0'


@contextmanager
def serve(handler: type[BaseHTTPRequestHandler], tls: ssl.SSLContext | None = None) -> Iterator[str]:
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        if tls is not None:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'{"https" if tls else "http"}://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def tls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ssl.SSLContext:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, '127.0.0.1')])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address('127.0.0.1'))]), False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / 'localhost.pem', tmp_path / 'localhost.key'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    monkeypatch.setenv('SSL_CERT_FILE', str(cert_path))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context


@pytest.fixture(autouse=True)
def clean_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.upper(), raising=False)


class Handler(BaseHTTPRequestHandler):
    def respond(self, status: int = 200, body: bytes = CONTENT) -> None:
        self.send_response(status)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header('Location', location)
        self.send_header('Content-Length', '0')
        self.end_headers()


@pytest.mark.parametrize('scheme', ['http', 'https'])
def test_proxy_url_credentials_are_sent_only_to_proxy(
    scheme: str, tls: ssl.SSLContext, monkeypatch: pytest.MonkeyPatch
):
    proxy_headers: list[str | None] = []
    origin_headers: list[str | None] = []

    class Origin(Handler):
        def do_GET(self) -> None:
            origin_headers.append(self.headers.get('Proxy-Authorization'))
            self.respond()

    with serve(Origin, tls if scheme == 'https' else None) as origin:
        port = urlsplit(origin).port

        class Proxy(Handler):
            def do_GET(self) -> None:
                auth = self.headers.get('Proxy-Authorization')
                proxy_headers.append(auth)
                if auth != PROXY_AUTH:
                    self.respond(407, b'')
                    return
                self.respond()

            def do_CONNECT(self) -> None:
                auth = self.headers.get('Proxy-Authorization')
                proxy_headers.append(auth)
                if auth != PROXY_AUTH:
                    self.respond(407, b'')
                    return
                assert self.path == f'127.0.0.1:{port}'
                with socket.create_connection(('127.0.0.1', port), timeout=3) as upstream:
                    self.send_response_only(200)
                    self.end_headers()
                    peers = {self.connection: upstream, upstream: self.connection}
                    while ready := select.select(list(peers), [], [], 3)[0]:
                        for source in ready:
                            data = source.recv(8192)
                            if not data:
                                return
                            peers[source].sendall(data)

        with serve(Proxy) as proxy:
            monkeypatch.setenv(f'{scheme}_proxy', proxy.replace('://', '://test:t%65st@'))
            assert b''.join(RetryingUrllib3Fetcher(socket_timeout=3).fetch(f'{origin}/wheel')) == CONTENT

    assert proxy_headers == [PROXY_AUTH]
    if scheme == 'https':
        assert origin_headers == [None]


@pytest.mark.parametrize(
    'rule, bypass',
    [
        ('cidr-match', True),
        ('cidr-other', False),
        ('cidr-hostname', False),
        ('port-match', True),
        ('port-other', False),
    ],
)
def test_no_proxy_routes_only_matching_literal_destination(rule: str, bypass: bool, monkeypatch: pytest.MonkeyPatch):
    class Origin(Handler):
        def do_GET(self) -> None:
            self.respond(body=b'origin')

    class Proxy(Handler):
        def do_GET(self) -> None:
            self.respond(body=b'proxy')

    with serve(Origin) as origin, serve(Proxy) as proxy:
        if rule.startswith('cidr'):
            url = origin.replace('127.0.0.1', 'localhost') if rule == 'cidr-hostname' else origin
            no_proxy = '10.0.0.0/8' if rule == 'cidr-other' else '127.0.0.0/8'
        else:
            url = origin.replace('127.0.0.1', 'localhost')
            port = urlsplit(origin).port
            no_proxy = f'localhost:{port if bypass else port - 1}'
        monkeypatch.setenv('http_proxy', proxy)
        monkeypatch.setenv('no_proxy', no_proxy)
        assert b''.join(RetryingUrllib3Fetcher(socket_timeout=3).fetch(f'{url}/wheel')) == (
            b'origin' if bypass else b'proxy'
        )


def test_redirects_reselect_proxy_without_leaking_proxy_auth(monkeypatch: pytest.MonkeyPatch):
    visits: list[tuple[str, str | None]] = []

    class Origin(Handler):
        def do_GET(self) -> None:
            visits.append((self.path, self.headers.get('Proxy-Authorization')))
            if self.path == '/start':
                self.redirect(f'{origin}/proxied')
            else:
                self.respond()

    class Proxy(Handler):
        def do_GET(self) -> None:
            visits.append((urlsplit(self.path).path, self.headers.get('Proxy-Authorization')))
            self.redirect(f'{direct}/final')

    with serve(Origin) as origin, serve(Proxy) as proxy:
        direct = origin.replace('127.0.0.1', 'localhost')
        monkeypatch.setenv('http_proxy', proxy.replace('://', '://test:test@'))
        monkeypatch.setenv('no_proxy', 'localhost')
        assert b''.join(RetryingUrllib3Fetcher(socket_timeout=3).fetch(f'{direct}/start')) == CONTENT

    assert visits == [('/start', None), ('/proxied', PROXY_AUTH), ('/final', None)]


def test_status_retries_and_redirects_share_budget_across_proxy_switch(monkeypatch: pytest.MonkeyPatch):
    paths: list[str] = []

    class Origin(Handler):
        def do_GET(self) -> None:
            paths.append(self.path)
            if len(paths) == 1:
                self.respond(503)
            elif self.path == '/start':
                self.redirect('/relative')
            else:
                self.redirect(f'{origin}/proxied')

    class Proxy(Handler):
        def do_GET(self) -> None:
            paths.append(urlsplit(self.path).path)
            self.respond(429)

    with serve(Origin) as origin, serve(Proxy) as proxy:
        monkeypatch.setenv('http_proxy', proxy)
        monkeypatch.setenv('no_proxy', 'localhost')
        url = f'{origin.replace("127.0.0.1", "localhost")}/start'
        with pytest.raises(DownloadHTTPError) as exc:
            b''.join(RetryingUrllib3Fetcher(socket_timeout=3).fetch(url))

    assert exc.value.status_code == 429
    assert paths == ['/start', '/start', '/relative', '/proxied']


def test_redirect_budget_exhaustion(monkeypatch: pytest.MonkeyPatch):
    requests: list[str] = []

    class Origin(Handler):
        def do_GET(self) -> None:
            requests.append(self.path)
            self.redirect(f'/{len(requests)}')

    monkeypatch.setenv('no_proxy', '*')
    with serve(Origin) as origin, pytest.raises(DownloadError) as exc:
        b''.join(RetryingUrllib3Fetcher(socket_timeout=3).fetch(f'{origin}/0'))

    assert isinstance(exc.value.__cause__, MaxRetryError)
    assert isinstance(exc.value.__cause__.reason, ResponseError)
    assert requests == ['/0', '/1', '/2', '/3']
