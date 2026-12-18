# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import errno
import hashlib
import ipaddress
import logging
import select
import socket
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import StreamRequestHandler, TCPServer
from threading import Thread
from urllib.parse import urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from tuf.api.exceptions import DownloadError, DownloadHTTPError
from urllib3.exceptions import MaxRetryError, ResponseError

from datadog_checks.downloader import download
from datadog_checks.downloader.download_v2 import RetryingUrllib3Fetcher, TUFPointerDownloader

pytestmark = pytest.mark.offline

CONTENT = b'downloader test response'
PROXY_AUTH = 'Basic dGVzdDp0ZXN0'
REPOSITORY_AUTH = 'Basic dGVzdDpvcmlnaW4='


@contextmanager
def serve(
    handler: type[BaseHTTPRequestHandler], tls: ssl.SSLContext | None = None, *, ipv6: bool = False
) -> Iterator[str]:
    if ipv6:

        class IPv6Server(ThreadingHTTPServer):
            address_family = socket.AF_INET6

        try:
            server = IPv6Server(('::1', 0), handler)
        except OSError as exc:
            if exc.errno in (errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT, errno.EADDRNOTAVAIL):
                pytest.skip('IPv6 loopback unavailable')
            raise
    else:
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    with server:
        if tls is not None:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host = '[::1]' if ipv6 else '127.0.0.1'
            yield f'{"https" if tls else "http"}://{host}:{server.server_port}'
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
def clean_proxy_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv('NETRC', raising=False)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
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
@pytest.mark.parametrize('include_proxy_scheme', [True, False])
def test_proxy_url_credentials_are_sent_only_to_proxy(
    scheme: str, include_proxy_scheme: bool, tls: ssl.SSLContext, monkeypatch: pytest.MonkeyPatch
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
            proxy_url = proxy.replace('://', '://test:t%65st@')
            if not include_proxy_scheme:
                proxy_url = proxy_url.removeprefix('http://')
            monkeypatch.setenv(f'{scheme}_proxy', proxy_url)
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
        ('cidr-host-bits-match', True),
        ('cidr-host-bits-other', False),
        ('port-match', True),
        ('port-other', False),
        ('hostname-case', True),
        ('ipv6-literal', True),
    ],
)
def test_no_proxy_routes_only_matching_literal_destination(rule: str, bypass: bool, monkeypatch: pytest.MonkeyPatch):
    class Origin(Handler):
        def do_GET(self) -> None:
            self.respond(body=b'origin')

    class Proxy(Handler):
        def do_GET(self) -> None:
            self.respond(body=b'proxy')

    with serve(Origin, ipv6=rule == 'ipv6-literal') as origin, serve(Proxy) as proxy:
        if rule.startswith('cidr'):
            url = origin.replace('127.0.0.1', 'localhost') if rule == 'cidr-hostname' else origin
            no_proxy = {
                'cidr-other': '10.0.0.0/8',
                'cidr-host-bits-match': '127.1.2.3/8',
                'cidr-host-bits-other': '10.1.2.3/8',
            }.get(rule, '127.0.0.0/8')
        elif rule == 'ipv6-literal':
            url, no_proxy = origin, '::1'
        else:
            url = origin.replace('127.0.0.1', 'localhost')
            port = urlsplit(origin).port
            no_proxy = 'LOCALHOST' if rule == 'hostname-case' else f'localhost:{port if bypass else port - 1}'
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


@pytest.mark.parametrize('auth_source', ['url', 'netrc'])
def test_repository_auth_stays_with_the_original_origin(
    auth_source: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    netrc_file = tmp_path / 'synthetic.netrc'
    netrc_file.write_text(
        'machine 127.0.0.1 login test password origin\nmachine localhost login other password secret\n'
    )
    netrc_file.chmod(0o600)
    monkeypatch.setenv('NETRC', str(netrc_file))
    visits: list[tuple[str, str | None]] = []
    pointer = {'digest': hashlib.sha256(CONTENT).hexdigest(), 'length': len(CONTENT), 'wheel_path': '/wheel'}
    monkeypatch.setattr(TUFPointerDownloader, 'get_pointer', lambda *args: pointer)

    class Repository(Handler):
        def do_GET(self) -> None:
            visits.append((self.path, self.headers.get('Authorization')))
            if self.path == '/wheel':
                self.redirect('/same-origin')
            elif self.path == '/same-origin':
                self.redirect(f'{other.replace("127.0.0.1", "injected:credential@localhost")}/other-origin')
            else:
                self.respond()

    class OtherOrigin(Handler):
        def do_GET(self) -> None:
            visits.append((self.path, self.headers.get('Authorization')))
            self.redirect(f'{repo}/back-to-repository')

    with serve(Repository) as repo, serve(OtherOrigin) as other, caplog.at_level(logging.DEBUG):
        url = repo.replace('://', '://test:ori%67in@') if auth_source == 'url' else repo
        if auth_source == 'url':
            netrc_file.write_text('machine 127.0.0.1 login wrong password wrong\n')
        downloader = TUFPointerDownloader(url)
        assert downloader.download('demo', '1.0', tmp_path).read_bytes() == CONTENT

    assert visits == [
        ('/wheel', REPOSITORY_AUTH),
        ('/same-origin', REPOSITORY_AUTH),
        ('/other-origin', None),
        ('/back-to-repository', None),
    ]
    assert 'test:ori%67in@' not in caplog.text
    assert 'test:origin@' not in caplog.text
    assert 'injected:credential@' not in caplog.text


@pytest.mark.parametrize('metadata_path', ['v1', 'v2'])
def test_repository_userinfo_not_logged_when_tuf_metadata_fetch_fails(
    metadata_path: str, caplog: pytest.LogCaptureFixture
):
    seen: list[str | None] = []

    class Repository(Handler):
        def do_GET(self) -> None:
            seen.append(self.headers.get('Authorization'))
            self.respond(401, b'')

    with serve(Repository) as repo, caplog.at_level(logging.DEBUG), pytest.raises(DownloadError) as exc:
        url = repo.replace('://', '://test:ori%67in@')
        if metadata_path == 'v1':
            download.TUFDownloader(url)
        else:
            TUFPointerDownloader(url).get_pointer('demo', '1.0')

    assert seen == [REPOSITORY_AUTH]
    assert 'test:ori%67in@' not in caplog.text + str(exc.value)
    assert 'test:origin@' not in caplog.text + str(exc.value)


@pytest.mark.parametrize('contents', ['default login other password secret\n', 'machine', None])
def test_repository_ignores_netrc_without_a_valid_host_entry(
    contents: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    rc_file = tmp_path / 'synthetic.netrc'
    monkeypatch.setenv('NETRC', str(rc_file))
    if contents is not None:
        rc_file.write_text(contents)
        rc_file.chmod(0o600)
    seen: list[str | None] = []

    class Repository(Handler):
        def do_GET(self) -> None:
            seen.append(self.headers.get('Authorization'))
            self.respond(401, b'')

    with serve(Repository) as repo, pytest.raises(DownloadHTTPError) as exc:
        TUFPointerDownloader(repo).get_pointer('demo', '1.0')

    assert exc.value.status_code == 401
    assert seen == [None]


def test_socks5h_passes_repository_hostname_to_proxy(monkeypatch: pytest.MonkeyPatch):
    visits: list[tuple[bytes, bytes]] = []

    class SocksFixture(StreamRequestHandler):
        def handle(self) -> None:
            # Answer locally rather than forwarding traffic or resolving the repository hostname.
            self.connection.settimeout(3)
            version, method_count = self.rfile.read(2)
            assert version == 5 and 2 in self.rfile.read(method_count)
            self.wfile.write(b'\x05\x02')
            assert self.rfile.read(2) == b'\x01\x04' and self.rfile.read(4) == b'test'
            assert self.rfile.read(1) == b'\x04' and self.rfile.read(4) == b'test'
            self.wfile.write(b'\x01\x00')
            assert self.rfile.read(4) == b'\x05\x01\x00\x03'
            host = self.rfile.read(self.rfile.read(1)[0])
            port = self.rfile.read(2)
            visits.append((host, port))
            self.wfile.write(b'\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x50')
            assert self.rfile.readline().startswith(b'GET /wheel HTTP/')
            while line := self.rfile.readline().strip():
                assert not line.lower().startswith(b'proxy-authorization:')
            self.wfile.write(b'HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nokay')

    with TCPServer(('127.0.0.1', 0), SocksFixture) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setenv('http_proxy', f'socks5h://test:t%65st@127.0.0.1:{server.server_address[1]}')
            assert b''.join(RetryingUrllib3Fetcher(socket_timeout=3).fetch('http://mirror.example.invalid/wheel')) == (
                b'okay'
            )
        finally:
            server.shutdown()
            thread.join()

    assert visits == [(b'mirror.example.invalid', b'\x00\x50')]
