# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import codecs
import json
import logging
import ssl
import sys
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from copy import copy
from datetime import timedelta
from functools import partial
from io import BytesIO, StringIO, TextIOBase
from ipaddress import IPv6Address
from math import isfinite
from time import monotonic
from typing import IO, TYPE_CHECKING, Any, Unpack

import httpx2
import requests
from binary import KIBIBYTE
from pydantic import ValidationError
from urllib3.util import parse_url

from datadog_checks.base.config import is_affirmative
from datadog_checks.base.errors import ConfigurationError

from ._http_telemetry import HTTPAttempt, HTTPRolloutTelemetry, request_error_outcome
from .headers import get_header, set_header
from .http import (
    DEFAULT_AIA_CHASING_MAX_DEPTH,
    LOGGER,
    get_http_request_defaults,
    get_tls_config_from_options,
    resolve_http_config,
    should_bypass_proxy,
)
from .http_exceptions import (
    HTTPClientConnectionError,
    HTTPClientConnectTimeoutError,
    HTTPClientInvalidURLError,
    HTTPClientLineTooLongError,
    HTTPClientPeerCertUnavailableError,
    HTTPClientReadTimeoutError,
    HTTPClientRequestError,
    HTTPClientSSLError,
    HTTPClientStatusError,
    HTTPClientTimeoutError,
    HTTPCookieConflictError,
)
from .http_protocol import HTTPClient, HTTPRequestOptions, HTTPRequestSnapshot, HTTPResponse
from .requests_adapter import RequestsResponseAdapter, translate_http_errors
from .tls import DEFAULT_PROTOCOL_VERSIONS, TlsConfig, create_ssl_context

FALLBACK_SOCKET_TIMEOUT = 1.0


def _snapshot(request: httpx2.Request) -> HTTPRequestSnapshot:
    return HTTPRequestSnapshot(request.method, str(request.url), request.headers)


def _tls_failure(error: BaseException | None) -> ssl.SSLError | None:
    while error is not None and not isinstance(error, ssl.SSLError):
        error = error.__cause__ or error.__context__
    return error


@contextmanager
def _translate_errors(response: HTTPX2Response | None = None) -> Iterator[None]:
    try:
        yield
    except (httpx2.HTTPError, httpx2.InvalidURL, httpx2.StreamError, UnicodeError, ssl.SSLError) as exc:
        error_type: type[HTTPClientRequestError]
        tls_failure = _tls_failure(exc)
        if isinstance(exc, (httpx2.InvalidURL, httpx2.UnsupportedProtocol)):
            error_type = HTTPClientInvalidURLError
        elif isinstance(exc, httpx2.ConnectTimeout):
            error_type = HTTPClientConnectTimeoutError
        elif isinstance(exc, httpx2.ReadTimeout):
            error_type = HTTPClientReadTimeoutError
        elif isinstance(exc, httpx2.TimeoutException):
            error_type = HTTPClientTimeoutError
        elif tls_failure is not None:
            error_type = HTTPClientSSLError
        elif response is not None and isinstance(exc, (httpx2.ReadError, httpx2.RemoteProtocolError)):
            # Consumers that ignore failed connections must still observe an interrupted response body.
            error_type = HTTPClientRequestError
        elif isinstance(exc, (httpx2.NetworkError, httpx2.ProxyError, httpx2.RemoteProtocolError)):
            error_type = HTTPClientConnectionError
        else:
            error_type = HTTPClientRequestError
        request = response._response.request if response is not None else None
        if isinstance(exc, httpx2.RequestError):
            try:
                request = exc.request
            except RuntimeError:  # No native request was attached.
                pass
        # h11, TLS and proxy errors may include wire values. Do not expose native messages or traceback chains.
        message = (
            'TLS certificate verification failed (CERTIFICATE_VERIFY_FAILED)'
            if isinstance(tls_failure, ssl.SSLCertVerificationError)
            else error_type.__name__
        )
        raise error_type(message, response, _snapshot(request) if request is not None else None) from None


def _split_lines[T: (bytes, str)](chunks: Iterator[T], cr: T, lf: T, pending: IO[T]) -> Iterator[T]:
    after_cr = False
    for chunk in chunks:
        if after_cr and chunk.startswith(lf):
            chunk = chunk[1:]
        after_cr = chunk.endswith(cr)
        for line in chunk.splitlines(keepends=True):
            split = line.splitlines()
            if split and split[0] == line:
                pending.write(line)
                continue

            complete = split[0] if split else chunk[:0]
            if pending.tell():
                pending.write(complete)
                pending.seek(0)
                complete = pending.read()
                pending.seek(0)
                pending.truncate()
            yield complete
    if pending.tell():
        pending.seek(0)
        yield pending.read()


class HTTPX2Cookies:
    """Use the native jar while retaining attributes when the check updates a cookie."""

    def __init__(self, cookies: httpx2.Cookies) -> None:
        self._cookies = cookies

    def get(
        self, name: str, default: str | None = None, *, domain: str | None = None, path: str | None = None
    ) -> str | None:
        try:
            return self._cookies.get(name, default, domain=domain.lower() if domain is not None else None, path=path)
        except httpx2.CookieConflict:
            raise HTTPCookieConflictError(f'Multiple persisted cookies match {name!r}') from None

    def set(self, name: str, value: str, *, domain: str = '', path: str = '/') -> None:
        domain = domain.lower()
        for cookie in self._cookies.jar:
            if (cookie.name, cookie.domain, cookie.path) == (name, domain, path) and not cookie.is_expired():
                updated = copy(cookie)
                updated.value = value
                self._cookies.jar.set_cookie(updated)
                return
        self._cookies.set(name, value, domain=domain, path=path)

    def delete(self, name: str, *, domain: str | None = None, path: str | None = None) -> None:
        try:
            self._cookies.delete(name, domain=domain.lower() if domain is not None else None, path=path)
        except KeyError:  # The exact domain/path lookup raises if the cookie does not exist.
            pass

    def clear(self) -> None:
        self._cookies.clear()


class HTTPX2Response:
    """Expose a native response and own the temporary client when a response is streamed."""

    def __init__(
        self,
        response: httpx2.Response,
        chunk_size: int,
        max_line_size: int | None = None,
        elapsed: timedelta | None = None,
        owner: httpx2.Client | None = None,
        attempt: HTTPAttempt | None = None,
    ) -> None:
        self._attempt = attempt
        if attempt is not None:
            if response.request.method == 'HEAD' or response.status_code in (204, 304):
                attempt.finish(response.status_code)
            else:
                attempt.watch_body(self)
        self._response = response
        self._chunk_size = chunk_size
        self._max_line_size = max_line_size
        self._elapsed = elapsed
        self._owner = owner
        self._content: bytes | None = None
        media_type = response.headers.get('Content-Type', '').partition(';')[0].lower()
        self.encoding = response.charset_encoding or (
            'ISO-8859-1' if 'text' in media_type else 'utf-8' if media_type == 'application/json' else None
        )

    @property
    def status_code(self) -> int:
        return self._response.status_code

    @property
    def content(self) -> bytes:
        if self._content is None:
            if self._max_line_size is None:
                with _translate_errors(self):
                    try:
                        self._content = self._response.read()
                    except Exception:
                        if self._attempt is not None:
                            self._attempt.finish('body_error')
                        raise
                    else:
                        if self._attempt is not None:
                            self._attempt.finish(self.status_code)
                    finally:
                        self.close()
            else:
                self._content = b''.join(self._iter_bytes(None))
        return self._content

    @property
    def text(self) -> str:
        content = self.content
        try:
            return content.decode(self.encoding or 'utf-8', errors='replace')
        except LookupError:
            return content.decode('utf-8', errors='replace')

    @property
    def headers(self) -> Mapping[str, str]:
        return self._response.headers

    @property
    def elapsed(self) -> timedelta:
        return self._elapsed if self._elapsed is not None else self._response.elapsed

    @property
    def cookies(self) -> Mapping[str, str]:
        return {cookie.name: cookie.value for cookie in self._response.cookies.jar if cookie.value is not None}

    @property
    def links(self) -> Mapping[str, Mapping[str, str]]:
        return self._response.links

    @property
    def url(self) -> str:
        return str(self._response.url)

    @property
    def history(self) -> list[HTTPX2Response]:
        return [HTTPX2Response(response, self._chunk_size) for response in self._response.history]

    @property
    def ok(self) -> bool:
        return self.status_code < 400

    @property
    def reason(self) -> str:
        return self._response.reason_phrase

    def json(self, **kwargs: Any) -> Any:
        content = self.content
        encoding = json.detect_encoding(content)
        try:
            document = content.decode(encoding, errors='surrogatepass')
        except UnicodeDecodeError as exc:
            document = content.decode(encoding, errors='replace')
            position = len(content[: exc.start].decode(encoding, errors='replace'))
            raise json.JSONDecodeError('Invalid JSON encoding', document, position) from exc
        return json.loads(document, **kwargs)

    def raise_for_status(self) -> None:
        if not self.ok:
            raise HTTPClientStatusError(f'HTTP status {self.status_code}', self, _snapshot(self._response.request))

    def close(self) -> None:
        if self._attempt is not None:
            self._attempt.finish('abandoned')
        with _translate_errors(self):
            try:
                self._response.close()
            finally:
                if self._owner is not None:
                    owner, self._owner = self._owner, None
                    owner.close()

    def get_peer_cert(self, binary_form: bool = False, *, raise_if_unavailable: bool = False) -> bytes | dict | None:
        stream = self._response.extensions.get('network_stream') if not self._response.is_closed else None
        ssl_object = stream.get_extra_info('ssl_object') if stream is not None else None
        getpeercert = getattr(ssl_object, 'getpeercert', None)
        if getpeercert is not None:
            return getpeercert(binary_form)
        if raise_if_unavailable:
            raise HTTPClientPeerCertUnavailableError('Cannot query the peer certificate for this response.', self)
        return None

    def _iter_bytes(self, chunk_size: int | None) -> Iterator[bytes]:
        if self._content is not None:
            size = chunk_size or len(self._content) or 1
            for offset in range(0, len(self._content), size):
                yield self._content[offset : offset + size]
            return

        # Do not wait for a whole chunk from the network before passing through a complete line.
        line_size = 0
        limit = self._max_line_size
        with _translate_errors(self):
            try:
                for chunk in self._response.iter_bytes():
                    if limit is not None:
                        for index, part in enumerate(chunk.split(b'\n')):
                            line_size = len(part) + (line_size if index == 0 else 0)
                            if line_size > limit:
                                raise HTTPClientLineTooLongError(
                                    f'Response contains a line longer than {limit} bytes',
                                    self,
                                    _snapshot(self._response.request),
                                )
                    size = chunk_size or len(chunk) or 1
                    for offset in range(0, len(chunk), size):
                        yield chunk[offset : offset + size]
            except Exception:
                if self._attempt is not None:
                    self._attempt.finish('body_error')
                raise
            else:
                if self._attempt is not None:
                    self._attempt.finish(self.status_code)
            finally:
                self.close()

    def _content_chunks(self, chunk_size: int | None) -> Iterator[bytes]:
        size = self._chunk_size if chunk_size is None else chunk_size
        if size <= 0:
            raise ValueError('chunk_size must be positive')
        return self._iter_bytes(size)

    def iter_content(self, chunk_size: int | None = None, decode_unicode: bool = False) -> Iterator[bytes | str]:
        chunks = self._content_chunks(chunk_size)
        if decode_unicode and self.encoding:
            yield from codecs.iterdecode(chunks, self.encoding, errors='replace')
        else:
            yield from chunks

    def iter_lines(self, chunk_size: int | None = None, decode_unicode: bool = False) -> Iterator[bytes | str]:
        chunks = self._content_chunks(chunk_size)
        if decode_unicode and self.encoding:
            with StringIO() as pending:
                yield from _split_lines(codecs.iterdecode(chunks, self.encoding, errors='replace'), '\r', '\n', pending)
        else:
            with BytesIO() as pending:
                yield from _split_lines(chunks, b'\r', b'\n', pending)

    def __enter__(self) -> HTTPX2Response:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __iter__(self) -> Iterator[bytes | str]:
        return self.iter_content(128)

    def __bool__(self) -> bool:
        return self.ok


def _require_proxy_route(request: httpx2.Request, *, mounts: Mapping[str, httpx2.BaseTransport | None]) -> None:
    url = request.url
    if url.scheme not in ('http', 'https'):
        raise HTTPClientInvalidURLError('Cannot follow a redirect outside HTTP or HTTPS', request=_snapshot(request))
    # Environment routes are native; only Agent bypass rules can require changing the client's mounts.
    no_proxy, bypass = request.extensions['datadog_proxy_policy']
    if no_proxy and bypass != should_bypass_proxy(str(url), no_proxy):
        raise ConfigurationError('httpx2 cannot follow a redirect across an Agent proxy bypass boundary')
    host = url.raw_host.decode('ascii')
    if ':' in host and '%' in host:
        address = IPv6Address(host.partition('%')[0])
        # A network mount ignores the interface scope, but an exact-host rule must not.
        if f'{url.scheme}://[{address}]/128' in mounts:
            authority = url.copy_with(port=None).netloc.decode('ascii')
            if f'{url.scheme}://{authority}' not in mounts:
                raise ConfigurationError('httpx2 requires a separate proxy route for a scoped IPv6 destination')


def _proxy_mount_pattern(name: str) -> str:
    if name in ('http', 'https', 'all'):
        return f'{name}://'
    parsed = httpx2.URL(name)
    host = parsed.raw_host.decode('ascii')
    pattern = f'{parsed.scheme}://{parsed.netloc.decode("ascii")}'
    # Accept the bare zone delimiter too, but pass the escaped authority to the mount parser.
    bare_pattern = f'{parsed.scheme}://[{host}]' if ':' in host and '%' in host else pattern
    if (
        parsed.scheme not in ('http', 'https')
        or parsed.port is not None
        or not host
        or '*' in host
        or name.lower() not in (pattern.lower(), bare_pattern.lower())
    ):
        raise ConfigurationError('httpx2 requires a scheme or an exact HTTP(S) host as a proxy mapping key')
    if ':' in host and '%' not in host:
        # A single-address network matches compressed and expanded spellings of the same address.
        return f'{parsed.scheme}://[{IPv6Address(host)}]/128'
    return pattern


def _proxy_transport(url: str, context: ssl.SSLContext, verify_proxy: bool) -> httpx2.HTTPTransport:
    try:
        proxy_url = httpx2.URL(url if '://' in url else f'http://{url}')
        if not proxy_url.host:
            raise httpx2.InvalidURL('Missing proxy host')
    except (httpx2.InvalidURL, UnicodeError):
        raise HTTPClientInvalidURLError('Invalid proxy URL') from None
    if proxy_url.scheme not in ('http', 'https', 'socks5h'):
        raise ConfigurationError('httpx2 supports only http, https, and socks5h proxy URLs')
    proxy_context = None
    if proxy_url.scheme == 'https':
        if verify_proxy:
            proxy_context = create_ssl_context({'tls_verify': True})
        elif sys.platform == 'linux':
            proxy_context = httpx2.create_ssl_context(trust_env=False)
            proxy_context.hostname_checks_common_name = False
    proxy = httpx2.Proxy(proxy_url, ssl_context=proxy_context)
    return httpx2.HTTPTransport(verify=context, trust_env=False, proxy=proxy)


NO_AUTH = httpx2.Auth()


def _auth_for_request(auth: Any, *, legacy_encoding: bool) -> httpx2.Auth | None:
    if auth is None:
        return None
    if auth is NO_AUTH or type(auth) is httpx2.DigestAuth or type(auth) is httpx2.BasicAuth:
        return auth
    if isinstance(auth, tuple) and len(auth) == 2 and all(isinstance(value, (str, bytes)) for value in auth):
        try:
            if legacy_encoding:
                return httpx2.BasicAuth(
                    *(value.encode('latin-1') if isinstance(value, str) else value for value in auth)
                )
            return httpx2.BasicAuth(*auth)
        except UnicodeError:
            raise ConfigurationError('httpx2 Basic credentials are not valid in the configured encoding') from None
    raise ConfigurationError('httpx2 requires Basic or native Digest authentication')


def _requests_fallback(
    request: httpx2.Request, chunk_size: int, native_attempt: HTTPAttempt | None
) -> RequestsResponseAdapter | None:
    # No Session: it can add environment auth, proxies, redirects and cookies. The adapter has no retries.
    path = request.url.raw_path
    if path.startswith(b'//') or any(not name.isascii() or not value.isascii() for name, value in request.headers.raw):
        return None
    url = str(request.url.copy_with(raw_path=path, fragment=None))
    try:
        headers = {name.decode('ascii'): value.decode('ascii') for name, value in request.headers.raw}
        prepared = requests.Request(request.method, url, headers=headers).prepare()
    except requests.RequestException:
        return None
    if prepared.url != url or parse_url(url).request_uri.encode() != path:
        return None
    deadlines = request.extensions['timeout']
    connect, read = deadlines['connect'], deadlines['read']
    if any(value is not None and (not isfinite(value) or value <= 0) for value in (connect, read)):
        return None
    timeout = (
        min(connect, FALLBACK_SOCKET_TIMEOUT) if connect is not None else FALLBACK_SOCKET_TIMEOUT,
        min(read, FALLBACK_SOCKET_TIMEOUT) if read is not None else FALLBACK_SOCKET_TIMEOUT,
    )
    attempt = native_attempt.start_fallback() if native_attempt is not None else None
    body_started = False
    try:
        with translate_http_errors(), closing(requests.adapters.HTTPAdapter(max_retries=0)) as adapter:
            started = monotonic()
            with adapter.send(prepared, timeout=timeout) as response:
                response.elapsed = timedelta(seconds=monotonic() - started)
                body_started = True
                _ = response.content
                if attempt is not None:
                    attempt.finish(response.status_code)
                return RequestsResponseAdapter(response, chunk_size)
    except Exception as exc:
        if attempt is not None:
            attempt.finish('body_error' if body_started else request_error_outcome(exc))
        exc.add_note('httpx2 failed before sending: TCP connection refused; Requests fallback also failed.')
        raise


class HTTPX2Wrapper:
    """Apply the neutral contract to native httpx2 clients, without a Requests session or adapter."""

    def __init__(
        self,
        instance: dict,
        init_config: dict,
        remapper: dict | None = None,
        logger: logging.Logger | logging.LoggerAdapter | None = None,
        *,
        aia_chasing_max_depth: int = DEFAULT_AIA_CHASING_MAX_DEPTH,
        tls_server_name: str | None = None,
        tls_verify_proxy: bool = False,
        tls_client_cert_error: type[Exception] | None = None,
        _rollout_telemetry: HTTPRolloutTelemetry | None = None,
    ) -> None:
        self._rollout_telemetry = _rollout_telemetry
        config = resolve_http_config(instance, init_config, remapper)
        for unsupported, active in (
            ('auth_token', config['auth_token'] is not None),
            (
                'Kerberos/NTLM authentication',
                any(value for key, value in config.items() if key.startswith(('kerberos', 'ntlm'))),
            ),
            ('tls_use_host_header', is_affirmative(config['tls_use_host_header'])),
            ('tls_server_name', tls_server_name is not None),
            ('tls_protocols_allowed', tuple(config['tls_protocols_allowed']) != DEFAULT_PROTOCOL_VERSIONS),
            ('aia_chasing_max_depth', aia_chasing_max_depth not in (0, DEFAULT_AIA_CHASING_MAX_DEPTH)),
        ):
            if active:
                raise ConfigurationError(f'httpx2 does not support {unsupported}; use the Requests backend')
        auth_type = config['auth_type']
        if not isinstance(auth_type, str) or (auth_type := auth_type.lower()) not in ('basic', 'digest'):
            raise ConfigurationError('httpx2 supports only Basic and Digest authentication')
        username, password = config['username'], config['password']
        has_credentials = username is not None and password is not None
        if auth_type == 'digest' or has_credentials:
            if not all(isinstance(value, (str, bytes)) for value in (username, password)):
                raise ConfigurationError(f'httpx2 {auth_type.title()} authentication requires a username and password')

        self.options, self._no_proxy = get_http_request_defaults(config, init_config)
        self.options['auth'] = (
            httpx2.DigestAuth(username, password)
            if auth_type == 'digest'
            else ((username, password) if has_credentials else None)
        )
        self._persistent_defaults: dict[str, Any] = {}
        self.tls_config = {key: value for key, value in config.items() if key.startswith('tls_')}
        self.trust_env = True
        self.ignore_tls_warning = is_affirmative(config['tls_ignore_warning'])
        self.persist_connections = is_affirmative(config['persist_connections'])
        self.max_line_size: int | None = None
        self._legacy_auth_encoding = is_affirmative(config['use_legacy_auth_encoding'])
        self._tls_verify_proxy = tls_verify_proxy
        self._tls_client_cert_error = tls_client_cert_error or HTTPClientSSLError
        self._log_requests = is_affirmative(config['log_requests'])
        self._logger = logger or LOGGER
        self._chunk_size = int(float(config['request_size']) * KIBIBYTE)
        self._cookie_jar = httpx2.Cookies()
        self.cookies = HTTPX2Cookies(self._cookie_jar)
        self._clients: dict[tuple[TlsConfig | None, tuple[tuple[str, str], ...], bool], httpx2.Client] = {}

    def close(self) -> None:
        for client in self._clients.values():
            client.close()
        self._clients.clear()
        self.cookies.clear()
        self._persistent_defaults.clear()

    def get_cookie(self, name: str, default: str | None = None) -> str | None:
        try:
            return self.cookies.get(name, default)
        except HTTPCookieConflictError:
            return default

    def should_bypass_proxy(self, url: str) -> bool:
        return should_bypass_proxy(url, self._no_proxy or [])

    def get_header(self, name: str, default: str | None = None) -> str | None:
        return get_header(self.options['headers'], name, default)

    def set_header(self, name: str, value: str) -> None:
        set_header(self.options['headers'], name, value)

    def disable_auth(self) -> None:
        # None lets the client derive Basic auth from the request URL.
        self.options['auth'] = NO_AUTH
        self._persistent_defaults.pop('auth', None)

    def get(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        return self._request('GET', url, options)

    def post(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        return self._request('POST', url, options)

    def head(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        return self._request('HEAD', url, options)

    def put(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        return self._request('PUT', url, options)

    def patch(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        return self._request('PATCH', url, options)

    def delete(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        return self._request('DELETE', url, options)

    def options_method(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        return self._request('OPTIONS', url, options)

    def _get_client(
        self, tls: TlsConfig | None, routes: dict[str, str], persist: bool, trust_env: bool
    ) -> httpx2.Client:
        if trust_env and self._tls_verify_proxy:
            raise ConfigurationError('Specify an explicit proxy to use independent proxy TLS verification with httpx2')
        key = (tls, tuple(sorted(routes.items())), trust_env)
        if persist and key in self._clients:
            return self._clients[key]
        if tls is None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        else:
            if (tls.tls_private_key or tls.tls_private_key_password) and not tls.tls_cert:
                raise ConfigurationError('httpx2 requires tls_cert with a client private key or password')
            tls_config = tls.model_dump()
            if tls.tls_cert and tls.tls_private_key_password is None:
                # An explicit empty password prevents OpenSSL from prompting on the Agent thread.
                tls_config['tls_private_key_password'] = ''
            try:
                context = create_ssl_context(tls_config, client_cert_error=self._tls_client_cert_error)
            except OSError as exc:
                if isinstance(exc, self._tls_client_cert_error):
                    raise
                raise HTTPClientSSLError('Cannot load TLS configuration') from None
        with _translate_errors():
            mounts: dict[str, httpx2.BaseTransport | None] = {
                pattern: _proxy_transport(proxy_url, context, self._tls_verify_proxy) if proxy_url else None
                for pattern, proxy_url in routes.items()
            }
            try:
                client = httpx2.Client(
                    verify=context,
                    mounts=mounts,
                    trust_env=trust_env,
                    cookies=self._cookie_jar.jar if persist else None,
                    event_hooks={'request': [partial(_require_proxy_route, mounts=mounts)]},
                )
            except ValueError:
                if not trust_env:
                    raise
                raise ConfigurationError('Invalid httpx2 environment proxy configuration') from None
        client.headers.clear()  # Use the wrapper's standard and configured defaults, not the library's defaults.
        if persist:
            self._clients[key] = client
        return client

    def _request(self, method: str, url: str, options: HTTPRequestOptions) -> HTTPResponse:
        with _translate_errors():
            target = httpx2.URL(url)
            if target.scheme == 'unix':
                raise ConfigurationError('httpx2 does not support Unix socket URLs')
            if target.scheme not in ('http', 'https') or not target.host:
                raise HTTPClientInvalidURLError('An absolute HTTP or HTTPS URL is required')

            persist = options.get('persist', self.persist_connections)
            defaults = self.options
            if persist:
                self._persistent_defaults.update(defaults)
                defaults = self._persistent_defaults
            settings: dict[str, Any] = {**defaults, **options}
            tls_options = get_tls_config_from_options(settings)
            try:
                tls = TlsConfig(**(self.tls_config | tls_options))
            except ValidationError:
                raise ConfigurationError('Invalid TLS configuration for httpx2') from None
            if options.get('cert') is not None:
                key = tls_options.get('tls_private_key')
                if (tls.tls_cert, key) != (self.tls_config['tls_cert'], self.tls_config['tls_private_key']):
                    tls = tls.model_copy(update={'tls_private_key': key, 'tls_private_key_password': None})
            headers = httpx2.Headers()
            for layer in (defaults.get('headers'), options.get('headers'), settings.get('extra_headers')):
                if layer:
                    for name, value in layer.items():
                        headers[name] = value
            if 'Proxy-Authorization' in headers:
                raise ConfigurationError('httpx2 requires proxy credentials in the proxy URL, not request headers')
            request_auth = options.get('auth')
            auth = _auth_for_request(
                defaults.get('auth') if request_auth is None else request_auth,
                legacy_encoding=self._legacy_auth_encoding,
            )
            timeout = settings.get('timeout')
            if isinstance(timeout, tuple):
                connect, read = timeout
                timeout = httpx2.Timeout(read, connect=connect, pool=connect)
            content: Any = None
            data = None
            if isinstance(body := settings.get('data'), Mapping):
                data = body
            elif isinstance(body, TextIOBase):
                content = (chunk.encode() for chunk in iter(lambda: body.read(65536), ''))
            else:
                content = bytes(body) if isinstance(body, bytearray) else body
            params = None
            if query := settings.get('params'):
                params = target.params.multi_items() + httpx2.QueryParams(query).multi_items()

            if self._log_requests:
                self._logger.debug('Sending HTTP %s request', method)
            if not self.ignore_tls_warning and not tls.tls_verify:
                self._logger.debug('TLS verification is disabled for this HTTP request')
            default_routes = defaults.get('proxies') or {}
            request_routes = options.get('proxies') or {}
            # Do not let environment bypass rules override an explicit proxy policy.
            trust_env = self.trust_env and not (default_routes or request_routes)
            no_proxy = (
                self._no_proxy if 'proxies' not in options and (any(default_routes.values()) or trust_env) else None
            )
            bypass = bool(no_proxy and should_bypass_proxy(str(target), no_proxy))
            routes = {}
            if not bypass:
                # Normalize before merging so a per-call route overrides any equivalent default key.
                for layer in (default_routes, request_routes):
                    for name, proxy_url in layer.items():
                        routes[_proxy_mount_pattern(name)] = proxy_url
            else:
                trust_env = False
        follow_redirects = settings['allow_redirects']
        # Only a direct HTTP request that cannot redirect is guaranteed not to need TLS.
        plaintext_only = target.scheme == 'http' and not follow_redirects and not trust_env and not any(routes.values())
        client = self._get_client(None if plaintext_only else tls, routes, persist, trust_env)
        with _translate_errors():
            response = None
            try:
                request = client.build_request(
                    method,
                    target,
                    params=params,
                    headers=headers,
                    timeout=timeout,
                    content=content,
                    data=data,
                    json=settings.get('json'),
                    cookies=settings.get('cookies'),
                    extensions={'datadog_proxy_policy': (no_proxy, bypass)},
                )
                stream = settings.get('stream', False)
                refused = None
                if (
                    plaintext_only
                    and not persist
                    and not stream
                    and method in ('GET', 'HEAD')
                    and body is None
                    and settings.get('json') is None
                    and auth is None
                    and not target.userinfo
                    and not {'authorization', 'cookie', 'content-length', 'transfer-encoding'}.intersection(
                        request.headers
                    )
                ):
                    # httpcore2 emits this only around the TCP connection, before TLS or an HTTP send.
                    def trace(event: str, info: dict[str, Any]) -> None:
                        nonlocal refused
                        error = info.get('exception')
                        if event == 'connection.connect_tcp.failed' and isinstance(
                            getattr(error, '__cause__', None), ConnectionRefusedError
                        ):
                            refused = error

                    request.extensions['trace'] = trace
                started = monotonic()
                attempt = HTTPAttempt(self._rollout_telemetry, 'httpx2') if self._rollout_telemetry else None
                try:
                    with _translate_errors():
                        try:
                            response = client.send(request, auth=auth, stream=True, follow_redirects=follow_redirects)
                        except httpx2.ConnectError as exc:
                            if refused is not None and exc.__cause__ is refused:
                                fallback = _requests_fallback(request, self._chunk_size, attempt)
                                if fallback is not None:
                                    client.close()
                                    return fallback
                            raise
                except Exception as exc:
                    if attempt is not None:
                        attempt.finish(request_error_outcome(exc))
                    raise
                result = HTTPX2Response(
                    response,
                    self._chunk_size,
                    self.max_line_size if stream else None,
                    timedelta(seconds=monotonic() - started),
                    None if persist else client,
                    attempt,
                )
                if not stream:
                    _ = result.content
                return result
            except BaseException:
                if response is not None:
                    response.close()
                if not persist:
                    client.close()
                raise


if TYPE_CHECKING:
    client: HTTPClient = HTTPX2Wrapper({}, {})
    response: HTTPResponse = HTTPX2Response(httpx2.Response(200), 16384)
