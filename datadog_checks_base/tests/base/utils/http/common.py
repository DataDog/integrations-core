# (C) Datadog, Inc. 2022-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import datetime
import os
import ssl
from collections import OrderedDict, deque
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from http.client import responses as http_reasons
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from threading import Thread
from typing import Any

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from requests.adapters import HTTPAdapter

from datadog_checks.base.utils.http import RequestsWrapper

DEFAULT_OPTIONS = {
    'auth': None,
    'cert': None,
    'headers': OrderedDict(
        [
            ('User-Agent', 'Datadog Agent/0.0.0'),
            ('Accept', '*/*'),
            ('Accept-Encoding', 'gzip, deflate'),
        ]
    ),
    'proxies': None,
    'timeout': (10.0, 10.0),
    'verify': True,
    'allow_redirects': True,
}

FIXTURE_PATH = os.path.join(os.path.dirname(__file__), '..', '..', '..', 'fixtures')


class RawResponse:
    def __init__(
        self,
        *,
        status_code: int,
        content: bytes,
        headers: Mapping[str, str],
        reason: str,
        content_chunks: Iterable[bytes] | None,
        stream_error: Exception | None,
    ) -> None:
        self.status = status_code
        self.headers = headers
        self.reason = reason
        self.version = 11
        self.closed = False
        self.released = False
        self._content = content
        self._content_chunks = tuple(content_chunks) if content_chunks is not None else None
        self._stream_error = stream_error

    def stream(self, chunk_size: int, decode_content: bool = False) -> Iterator[bytes]:
        if self._content_chunks is None:
            yield from (
                self._content[offset : offset + chunk_size] for offset in range(0, len(self._content), chunk_size)
            )
        else:
            yield from self._content_chunks
        if self._stream_error is not None:
            raise self._stream_error

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        self.released = True


class RequestsTransport(HTTPAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.closed = False
        self.requests: list[requests.PreparedRequest] = []
        self.raw_responses: list[RawResponse] = []
        self._outcomes: deque[RawResponse | Exception] = deque()

    def respond(
        self,
        *,
        status_code: int = 200,
        content: bytes = b'',
        headers: Mapping[str, str] | None = None,
        reason: str | None = None,
        content_chunks: Iterable[bytes] | None = None,
        stream_error: Exception | None = None,
    ) -> None:
        self._outcomes.append(
            RawResponse(
                status_code=status_code,
                content=content,
                headers=headers or {},
                reason=http_reasons.get(status_code, '') if reason is None else reason,
                content_chunks=content_chunks,
                stream_error=stream_error,
            )
        )

    def raise_exception(self, error: Exception) -> None:
        self._outcomes.append(error)

    def close(self) -> None:
        self.closed = True
        super().close()

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: Any = None,
        verify: bool | str = True,
        cert: Any = None,
        proxies: Mapping[str, str] | None = None,
    ) -> requests.Response:
        self.requests.append(request)
        if not self._outcomes:
            raise AssertionError(f'No transport outcome configured for {request.method} {request.url}')

        outcome = self._outcomes.popleft()
        if isinstance(outcome, Exception):
            if isinstance(outcome, requests.RequestException) and outcome.request is None:
                outcome.request = request
            raise outcome

        self.raw_responses.append(outcome)
        return self.build_response(request, outcome)


def create_requests_client(
    transport: RequestsTransport, instance: dict[str, Any] | None = None, *, agnostic: bool = True
) -> RequestsWrapper:
    """Return a client that sends requests through the transport, in agnostic mode unless told otherwise."""
    session = requests.Session()
    session.mount('http://', transport)
    client = RequestsWrapper(instance or {}, {}, session=session, agnostic=agnostic)
    client.persist_connections = True
    return client


def get_wire_headers(http, url='http://example.com/hello', **options):
    """Return headers from the prepared outgoing request."""
    transport = RequestsTransport()
    transport.respond()
    http.session.mount('http://', transport)
    http.get(url, persist=True, **options)

    return transport.requests[0].headers


def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def cert_name(common_name):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def cert_builder(subject, issuer, key):
    now = datetime.datetime.now(datetime.timezone.utc)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
    )


@contextmanager
def run_server[T: TCPServer](server: T, *, poll_interval: float = 0.5) -> Iterator[T]:
    thread = Thread(target=server.serve_forever, kwargs={'poll_interval': poll_interval})
    thread.daemon = True
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def write_cert(path, cert):
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def self_signed_tls_server(
    tmp_path: Path, handler: type[BaseHTTPRequestHandler]
) -> tuple[ThreadingHTTPServer, str, list[bool]]:
    """Create a loopback TLS listener and return its leaf fingerprint and handshake observations."""
    handshakes: list[bool] = []
    key = private_key()
    name = cert_name('self-signed TLS fixture')
    certificate = cert_builder(name, name, key).sign(key, hashes.SHA256())
    cert_path, key_path = tmp_path / 'certificate.pem', tmp_path / 'key.pem'
    write_cert(cert_path, certificate)
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_context.load_cert_chain(cert_path, key_path)
    ssl_context.sni_callback = lambda *args: handshakes.append(True)
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    server.socket = ssl_context.wrap_socket(server.socket, server_side=True)
    fingerprint = certificate.fingerprint(hashes.SHA1()).hex().upper()
    return server, fingerprint, handshakes
