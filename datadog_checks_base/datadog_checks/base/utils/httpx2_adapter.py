# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import platform
import ssl
from collections.abc import Iterator, Mapping
from http.client import HTTPMessage
from io import TextIOBase
from os.path import isdir
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Never
from urllib.parse import unquote, urlsplit, urlunsplit
from weakref import finalize

import httpcore2
import httpx2
import requests
from requests.adapters import HTTPAdapter
from requests.utils import prepend_scheme_if_needed, select_proxy
from urllib3.exceptions import DecodeError, LocationParseError
from urllib3.response import GzipDecoder, MultiDecoder
from urllib3.response import HTTPResponse as Urllib3Response
from urllib3.util import create_urllib3_context

from datadog_checks.base.errors import ConfigurationError

from .http import ProxiedOriginSSLError, RequestsWrapper, get_tls_config_from_options
from .http_protocol import HTTPClient
from .tls import TlsConfig, create_ssl_context


def _raise_requests_error(
    error: Exception,
    request: requests.PreparedRequest,
    *,
    proxied: bool,
    proxy_tls_failed: bool = False,
    reading_body: bool = False,
) -> Never:
    # The wrapper translates these at its existing boundaries, including redirect and authentication retries.
    exceptions = requests.exceptions
    if isinstance(error, httpx2.LocalProtocolError):
        # The transport message can include raw header values; keep it out of logs and displayed tracebacks.
        raise exceptions.RequestException(
            'HTTP request could not be processed by the transport protocol', request=request
        ) from None
    if isinstance(error, httpx2.RemoteProtocolError) or (reading_body and isinstance(error, httpx2.ReadError)):
        if proxy_tls_failed:
            raise exceptions.ProxyError('Proxy TLS handshake failed', request=request) from None
        # Keep body failures visible to callers that ignore connection failures.
        protocol_error = exceptions.ChunkedEncodingError if reading_body else exceptions.ConnectionError
        raise protocol_error(
            'HTTP response could not be processed by the transport protocol', request=request
        ) from None
    if proxy_tls_failed:
        # A proxy TLS failure must not trigger origin issuer recovery.
        kind = exceptions.ProxyError
    elif isinstance(error, (httpx2.InvalidURL, httpx2.UnsupportedProtocol, UnicodeError)):
        kind = exceptions.InvalidURL
    elif isinstance(error, httpx2.ConnectTimeout):
        kind = exceptions.ConnectTimeout
    elif isinstance(error, httpx2.ReadTimeout):
        kind = exceptions.ReadTimeout
    elif isinstance(error, httpx2.TimeoutException):
        kind = exceptions.Timeout
    elif isinstance(error, httpx2.ProxyError):
        kind = exceptions.ProxyError
    elif isinstance(error, httpx2.NetworkError):
        # httpcore2 can suppress the original socket exception with `raise ... from None`.
        chain = set()
        cause: BaseException | None = error
        while cause is not None and cause not in chain and not isinstance(cause, ssl.SSLError):
            chain.add(cause)
            cause = cause.__cause__ or cause.__context__
        if isinstance(cause, ssl.SSLError):
            kind = ProxiedOriginSSLError if proxied else exceptions.SSLError
        else:
            kind = exceptions.ConnectionError
    elif isinstance(error, httpx2.DecodingError):
        kind = exceptions.ContentDecodingError
    else:
        kind = exceptions.RequestException
    raise kind(str(error), request=request) from error


class HTTPX2RawResponse(Urllib3Response):
    """Present the response metadata needed by Requests' cookies and auth hooks, without a urllib3 connection."""

    def __init__(self, response: httpx2.Response, request: requests.PreparedRequest, *, proxied: bool) -> None:
        message = HTTPMessage()
        for name, value in response.headers.multi_items():
            message.add_header(name, value)
        super().__init__(
            headers=dict(response.headers),
            status=response.status_code,
            reason=response.reason_phrase,
            original_response=SimpleNamespace(msg=message),
            preload_content=False,
        )
        self._response = response
        self._request = request
        self._proxied = proxied
        network_stream = response.extensions.get('network_stream')
        self._ssl_object = network_stream.get_extra_info('ssl_object') if network_stream is not None else None
        # Kerberos and NTLM read the verified connection's TLS channel binding through this urllib3 path.
        self._fp = SimpleNamespace(fp=SimpleNamespace(raw=SimpleNamespace(_sock=self._ssl_object)))

    @property
    def connection(self) -> Any:
        if self._ssl_object is not None and not self._response.is_closed:
            return SimpleNamespace(sock=self)
        return None

    def getpeercert(self, binary_form: bool = False) -> bytes | dict | None:
        # The underlying TLS object varies with the proxy and may only accept positional arguments.
        assert self._ssl_object is not None
        return self._ssl_object.getpeercert(binary_form)

    @property
    def closed(self) -> bool:
        return self._response.is_closed

    def _iter_decoded_bytes(self) -> Iterator[bytes]:
        encodings = [value.strip().lower() for value in self.headers.get('Content-Encoding', '').split(',')]
        encodings = [value for value in encodings if value != 'identity']
        if not {'gzip', 'x-gzip'}.intersection(encodings) or not all(
            value in Urllib3Response.CONTENT_DECODERS for value in encodings
        ):
            yield from self._response.iter_bytes()
            return

        # httpx2 2.18.1 drops later gzip members; use a member-aware decoder with bounded output.
        limit = 2**16
        try:
            decoder = GzipDecoder() if len(encodings) == 1 else MultiDecoder(','.join(encodings))
            for data in self._response.iter_raw():
                while decoded := decoder.decompress(data, max_length=limit):
                    yield decoded
                    if len(decoded) < limit:
                        break
                    data = b''
            if tail := decoder.flush():
                yield tail
        except (DecodeError, *Urllib3Response.DECODER_ERROR_CLASSES):
            raise httpx2.DecodingError('Failed to decode the HTTP response') from None

    def stream(self, amt: int | None = 2**16, decode_content: bool | None = None) -> Iterator[bytes]:
        if self.closed:
            return
        try:
            chunks = self._iter_decoded_bytes() if decode_content else self._response.iter_raw()
            for chunk in chunks:
                if amt is None:
                    yield chunk
                else:
                    for start in range(0, len(chunk), amt):
                        yield chunk[start : start + amt]
        except httpx2.HTTPError as exc:
            self.close()
            _raise_requests_error(exc, self._request, proxied=self._proxied, reading_body=True)

    def read(self, amt: int | None = None, decode_content: bool | None = None, **kwargs: Any) -> bytes:
        # Redirect handling drains the raw body if decoding fails.
        return b''.join(self.stream(amt=amt, decode_content=decode_content))

    def close(self) -> None:
        self._response.close()


type TransportCache = dict[
    tuple[TlsConfig | None, str | None, str | None, str | None, str | None], tuple[httpx2.HTTPTransport, bool]
]


def _close_transports(transports: TransportCache) -> None:
    for transport, _ in transports.values():
        transport.close()
    transports.clear()


def _create_token_ssl_context(ca_bundle: str) -> ssl.SSLContext:
    context = create_urllib3_context()
    if isdir(ca_bundle):
        context.load_verify_locations(capath=ca_bundle)
    else:
        context.load_verify_locations(cafile=ca_bundle)
    return context


class HTTPX2Adapter(HTTPAdapter):
    """Send Requests-prepared messages through httpx2.

    With `tls_config=None`, token sessions use their own Requests-resolved verification and client certificate settings.
    Only HTTP, HTTPS, and SOCKS5h proxies are supported; `tls_use_host_header` cannot override the TLS identity.
    """

    def __init__(
        self,
        tls_config: Mapping[str, Any] | None,
        *,
        use_host_header: bool,
        server_name: str | None,
        verify_proxy: bool,
        client_cert_error: type[Exception] | None,
    ) -> None:
        self._tls_config = tls_config
        self._use_host_header = use_host_header
        self._server_name = server_name
        self._verify_proxy = verify_proxy
        self._client_cert_error = client_cert_error
        self._transports: TransportCache = {}
        finalize(self, _close_transports, self._transports)

    def close(self) -> None:
        _close_transports(self._transports)

    def _create_origin_context(
        self, tls_config: Mapping[str, Any], request: requests.PreparedRequest
    ) -> ssl.SSLContext:
        if self._tls_config is not None or not tls_config['tls_verify']:
            return create_ssl_context(tls_config, client_cert_error=self._client_cert_error)

        # Use the token session's CA bundle without adding the Agent's default trust roots.
        try:
            context = _create_token_ssl_context(
                tls_config.get('tls_ca_cert') or requests.adapters.DEFAULT_CA_BUNDLE_PATH
            )
            if client_cert := tls_config.get('tls_cert'):
                context.load_cert_chain(client_cert, keyfile=tls_config.get('tls_private_key'))
        except ssl.SSLError:
            raise requests.exceptions.SSLError(
                'Cannot load TLS trust material for the token request', request=request
            ) from None
        return context

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: Any = None,
        verify: Any = True,
        cert: Any = None,
        proxies: Mapping[str, str] | None = None,
    ) -> requests.Response:
        assert request.url is not None and request.method is not None
        url = urlsplit(request.url)
        uds = None
        proxy_scheme = None
        if url.scheme == 'unix':
            uds = unquote(url.netloc)
            request_url = urlunsplit(('http', 'localhost', url.path, url.query, ''))
            proxy_url = None
        else:
            request_url = request.url
            proxy_url = select_proxy(request.url, proxies) or None
            if proxy_url:
                try:
                    proxy_url = prepend_scheme_if_needed(proxy_url, 'http')
                    proxy_scheme = urlsplit(proxy_url).scheme
                except (LocationParseError, ValueError):
                    raise requests.exceptions.InvalidURL('Invalid proxy URL', request=request) from None

        server_name = None
        tls_config = None
        if url.scheme == 'https':
            # Environment settings must not override the managed TLS policy.
            tls_config = self._tls_config
            if tls_config is None:
                tls_config = {'tls_verify': True, **get_tls_config_from_options({'verify': verify, 'cert': cert})}
            if self._use_host_header:
                host = (request.headers.get('Host') or '').lower()
                hostname = url.hostname
                # urlsplit removes IPv6 brackets; match them without accepting a port in Host.
                same_bracketed_ipv6 = hostname is not None and ':' in hostname and host == f'[{hostname}]'
                if host and host != hostname and not same_bracketed_ipv6:
                    raise ConfigurationError('httpx2 cannot use tls_use_host_header to override the TLS identity')
            else:
                server_name = self._server_name

        if proxy_scheme is not None and proxy_scheme not in ('http', 'https', 'socks5h'):
            # httpcore2 resolves hostnames on the proxy, even when its URL uses socks5://.
            raise ConfigurationError('httpx2 supports only http, https, and socks5h proxy URLs')

        proxy_tls_failed = False

        def track_proxy_tls(event: str, info: dict[str, Any]) -> None:
            nonlocal proxy_tls_failed
            # When tunneling, the proxy's own handshake is on connection.*, not proxy.* (the origin's TLS).
            if event == 'connection.start_tls.failed':
                proxy_tls_failed = True

        verify_https_proxy = self._verify_proxy and proxy_scheme == 'https'
        proxy_ca_bundle = None
        if verify_https_proxy and self._tls_config is None and verify:
            proxy_ca_bundle = verify if isinstance(verify, str) else requests.adapters.DEFAULT_CA_BUNDLE_PATH
        key = (
            TlsConfig(**tls_config) if tls_config is not None else None,
            proxy_url,
            uds,
            server_name,
            proxy_ca_bundle,
        )
        try:
            if key not in self._transports:
                proxy = None
                if proxy_url is not None:
                    try:
                        proxy = httpx2.Proxy(proxy_url)
                    except (httpx2.InvalidURL, UnicodeError):
                        raise requests.exceptions.InvalidURL('Invalid proxy URL', request=request) from None
                    if verify_https_proxy:
                        if proxy_ca_bundle:
                            # Share the token's CA roots with the proxy, not its client credentials.
                            try:
                                proxy.ssl_context = _create_token_ssl_context(proxy_ca_bundle)
                            except OSError:
                                raise requests.exceptions.SSLError(
                                    'Cannot load TLS trust material for the token proxy', request=request
                                ) from None
                        else:
                            proxy.ssl_context = create_ssl_context({'tls_verify': True})
                    elif proxy_scheme == 'https' and url.scheme == 'https' and platform.system() == 'Linux':
                        # Keep the transport's default proxy roots while matching Requests' tunnel hostname policy.
                        proxy_context = httpcore2.default_ssl_context()
                        proxy_context.hostname_checks_common_name = False
                        proxy.ssl_context = proxy_context
                transport = httpx2.HTTPTransport(
                    verify=self._create_origin_context(tls_config, request) if tls_config is not None else True,
                    trust_env=False,  # The session already resolved proxy and CA settings.
                    proxy=proxy,
                    uds=uds,
                )
                self._transports[key] = (transport, proxy is not None and proxy.auth is not None)
            transport, proxy_has_auth = self._transports[key]

            connect, read = timeout if isinstance(timeout, tuple) else (timeout, timeout)
            extensions: dict[str, Any] = {
                'timeout': {'connect': connect, 'read': read, 'write': read, 'pool': connect},
            }
            if proxy_scheme == 'https':
                extensions['trace'] = track_proxy_tls
            if server_name:
                # Key the pool on the same name so a different TLS identity cannot reuse this connection.
                extensions['sni_hostname'] = server_name
            headers = request.headers
            body = request.body
            if isinstance(body, bytearray):
                body = bytes(body)
            elif isinstance(body, TextIOBase):
                # Requests may have counted characters or bytes in the file's original encoding.
                # Let httpx2 frame the UTF-8 chunks, without altering the prepared request used for retries.
                headers = headers.copy()
                headers.pop('Content-Length', None)
                read_text = body.read
                body = (chunk.encode() for chunk in iter(lambda: read_text(65536), ''))
            elif hasattr(body, 'read'):
                read_body = body.read
                body = iter(lambda: read_body(65536), b'')
            if (
                url.scheme == 'http'
                and proxy_scheme in ('http', 'https')
                and proxy_has_auth
                and 'Proxy-Authorization' in headers
            ):
                # Let the transport use the selected proxy's credentials, not the prepared header.
                headers = headers.copy()
                del headers['Proxy-Authorization']
            wire_request = httpx2.Request(
                request.method, request_url, headers=headers, content=body, extensions=extensions
            )
            response = transport.handle_request(wire_request)
        except (httpx2.HTTPError, httpx2.InvalidURL, UnicodeError) as exc:
            _raise_requests_error(exc, request, proxied=proxy_url is not None, proxy_tls_failed=proxy_tls_failed)

        try:
            return self.build_response(request, HTTPX2RawResponse(response, request, proxied=proxy_url is not None))
        except BaseException:
            response.close()
            raise


class HTTPX2Wrapper(RequestsWrapper):
    """Reuse Requests policy and authentication while sending via httpx2's transport."""

    _backend = 'httpx2'

    def _configure_adapters(self, session: requests.Session) -> None:
        adapter = self._create_https_adapter(self.tls_config)
        # Mount HTTPS before the first send too: an HTTP request may follow an HTTPS redirect.
        for scheme in ('http', 'https', 'unix'):
            session.mount(f'{scheme}://', adapter)

    def _create_https_adapter(self, tls_config: Mapping[str, Any]) -> HTTPAdapter:
        return HTTPX2Adapter(
            tls_config,
            use_host_header=self.tls_use_host_header,
            server_name=self._tls_server_name,
            verify_proxy=self._tls_verify_proxy,
            client_cert_error=self._tls_client_cert_error,
        )

    def handle_auth_token(self, **request: Any) -> None:
        super().handle_auth_token(configure_token_session=self._configure_token_session, **request)

    @staticmethod
    def _configure_token_session(session: requests.Session) -> None:
        # Token readers have their own settings and must not inherit origin credentials or client certificates.
        adapter = HTTPX2Adapter(
            None,
            use_host_header=False,
            server_name=None,
            verify_proxy=True,
            client_cert_error=None,
        )
        session.mount('http://', adapter)
        session.mount('https://', adapter)


if TYPE_CHECKING:
    client: HTTPClient = HTTPX2Wrapper({}, {})
