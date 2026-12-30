# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from enum import Enum, auto
from http.cookiejar import Cookie, CookieJar
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Unpack
from urllib.parse import urlsplit

from datadog_checks.base.utils.headers import get_default_headers
from datadog_checks.base.utils.headers import get_header as get_header_value
from datadog_checks.base.utils.headers import set_header as set_header_value
from datadog_checks.base.utils.http_exceptions import (
    HTTPClientPeerCertUnavailableError,
    HTTPClientStatusError,
    HTTPCookieConflictError,
)
from datadog_checks.base.utils.http_protocol import HTTPHeaders, HTTPRequestOptions, HTTPResponse
from datadog_checks.base.utils.tls import TlsConfig

__all__ = ['FakeHTTPClient', 'FakeHTTPResponse', 'RecordedClient', 'RecordedRequest']

JSON_RESULT_UNSET = object()
SUPPRESSED_AUTH = object()
OPTION_UNSET = object()


class UnsetResponseResult(Enum):
    TOKEN = auto()


RESPONSE_RESULT_UNSET = UnsetResponseResult.TOKEN


def _snapshot_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {name: _snapshot_value(item) for name, item in value.items()}
    if isinstance(value, list):
        return [_snapshot_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_snapshot_value(item) for item in value)
    # Request bodies and authentication objects may not be copyable.
    return value


def _snapshot_options(options: Mapping[str, Any]) -> Mapping[str, Any]:
    """Copy the plain data in each option so the fake and its callers share no mutable state."""
    return MappingProxyType({name: _snapshot_value(value) for name, value in options.items()})


@dataclass(frozen=True, slots=True)
class RecordedRequest:
    """A request captured by `FakeHTTPClient`."""

    method: str
    url: str
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, 'method', self.method.upper())
        object.__setattr__(self, 'options', _snapshot_options(self.options))


@dataclass(frozen=True, slots=True)
class RecordedClient:
    """The configuration a client was created with through `FakeHTTPClient.create_client`."""

    instance: Mapping[str, Any] = field(default_factory=dict)
    init_config: Mapping[str, Any] = field(default_factory=dict)
    remapper: Mapping[str, Any] = field(default_factory=dict)
    aia_chasing_max_depth: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, 'instance', _snapshot_options(self.instance))
        object.__setattr__(self, 'init_config', _snapshot_options(self.init_config))
        object.__setattr__(self, 'remapper', _snapshot_options(self.remapper))


@dataclass(frozen=True, slots=True)
class RegisteredResponse:
    method: str
    url: str
    outcome: HTTPResponse | Exception
    match_options: Mapping[str, Any]
    once: bool


class FakeHTTPResponse:
    """Backend-neutral response whose outcomes are configured directly by tests."""

    def __init__(
        self,
        *,
        status_code: int = 200,
        content: bytes = b'',
        text: str | UnsetResponseResult = RESPONSE_RESULT_UNSET,
        headers: Mapping[str, str] | None = None,
        json_result: Any = JSON_RESULT_UNSET,
        json_error: Exception | None = None,
        content_chunks: Iterable[bytes | str] | UnsetResponseResult = RESPONSE_RESULT_UNSET,
        lines: Iterable[bytes | str] | UnsetResponseResult = RESPONSE_RESULT_UNSET,
        stream_error: Exception | None = None,
        status_error: HTTPClientStatusError | None = None,
        encoding: str | None = None,
        elapsed: timedelta = timedelta(),
        cookies: Mapping[str, str] | None = None,
        links: Mapping[str, Mapping[str, str]] | None = None,
        url: str = '',
        history: Iterable[HTTPResponse] = (),
        reason: str = '',
        peer_cert: bytes | dict | None | UnsetResponseResult = RESPONSE_RESULT_UNSET,
    ) -> None:
        resolved_text = (
            content.decode(encoding or 'utf-8', errors='replace') if isinstance(text, UnsetResponseResult) else text
        )
        resolved_content_chunks = (
            ((content,) if content else ()) if isinstance(content_chunks, UnsetResponseResult) else content_chunks
        )
        if status_error is None and status_code >= 400:
            error_kind = 'Client Error' if status_code < 500 else 'Server Error'
            status_error = HTTPClientStatusError(f'{status_code} {error_kind}')

        self.status_code: int = status_code
        self.content: bytes = content
        self.text: str = resolved_text
        self.headers: Mapping[str, str] = HTTPHeaders(headers or {})
        self.encoding: str | None = encoding
        self.elapsed: timedelta = elapsed
        self.cookies: Mapping[str, str] = MappingProxyType(dict(cookies or {}))
        self.links: Mapping[str, Mapping[str, str]] = MappingProxyType(
            {name: MappingProxyType(dict(link)) for name, link in (links or {}).items()}
        )
        self.url: str = url
        self.history: list[HTTPResponse] = list(history)
        self.closed = False
        self._json_result = json_result
        self._json_error = json_error
        self._content_chunks = tuple(resolved_content_chunks)
        # Derived lines are resolved on read because callers may set the encoding after the response is created.
        self._lines = None if isinstance(lines, UnsetResponseResult) else tuple(lines)
        self._stream_error = stream_error
        self._status_error = status_error
        self._reason = reason
        self._peer_cert = peer_cert

    @property
    def ok(self) -> bool:
        return self.status_code < 400

    @property
    def reason(self) -> str:
        return self._reason

    def json(self, **kwargs: Any) -> Any:
        if self._json_error is not None:
            raise self._json_error
        if self._json_result is JSON_RESULT_UNSET:
            raise AssertionError('No JSON result was configured for this fake response.')
        return copy.deepcopy(self._json_result)

    def raise_for_status(self) -> None:
        if self._status_error is None:
            return
        if self._status_error.response is None:
            self._status_error.response = self
        raise self._status_error

    def close(self) -> None:
        self.closed = True

    def get_peer_cert(self, binary_form: bool = False, *, raise_if_unavailable: bool = False) -> bytes | dict | None:
        if self.closed or isinstance(self._peer_cert, UnsetResponseResult):
            if raise_if_unavailable:
                raise HTTPClientPeerCertUnavailableError('Cannot query the peer certificate for this response.', self)
            return None
        return self._peer_cert

    def iter_content(self, chunk_size: int | None = None, decode_unicode: bool = False) -> Iterator[bytes | str]:
        yield from self._content_chunks
        if self._stream_error is not None:
            raise self._stream_error

    def iter_lines(self, chunk_size: int | None = None, decode_unicode: bool = False) -> Iterator[bytes | str]:
        if self._lines is not None:
            yield from self._lines
        elif decode_unicode and self.encoding is not None:
            yield from self.content.decode(self.encoding, errors='replace').splitlines()
        else:
            yield from self.content.splitlines()
        if self._stream_error is not None:
            raise self._stream_error

    def __enter__(self) -> FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool | None:
        self.close()
        return None

    def __iter__(self) -> Iterator[bytes | str]:
        return self.iter_content()

    def __bool__(self) -> bool:
        return self.ok


class FakeCookies:
    """Implements `HTTPCookies` over a standard library cookie jar, so the fake loads no HTTP library."""

    def __init__(self) -> None:
        self._jar = CookieJar()

    def get(
        self, name: str, default: str | None = None, *, domain: str | None = None, path: str | None = None
    ) -> str | None:
        matches = list(self._matching(name, domain, path))
        if len(matches) > 1:
            raise HTTPCookieConflictError(f'There are multiple cookies with name, {name!r}')
        # A cookie without a value counts as missing, as in `requests`.
        if not matches or matches[0].value is None:
            return default
        return matches[0].value

    def set(self, name: str, value: str, *, domain: str = '', path: str = '/') -> None:
        domain = domain.lower()
        existing = next((cookie for cookie in self._matching(name, domain, path) if not cookie.is_expired()), None)
        if existing is not None:
            cookie = copy.copy(existing)
            cookie.value = value
        else:
            cookie = Cookie(
                version=0,
                name=name,
                value=value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=bool(domain),
                domain_initial_dot=domain.startswith('.'),
                path=path,
                path_specified=bool(path),
                secure=False,
                expires=None,
                discard=True,
                comment=None,
                comment_url=None,
                rest={},
            )
        self._jar.set_cookie(cookie)

    def delete(self, name: str, *, domain: str | None = None, path: str | None = None) -> None:
        # Collect first: removing cookies while iterating the jar mutates it.
        for cookie in list(self._matching(name, domain, path)):
            self._jar.clear(cookie.domain, cookie.path, cookie.name)

    def clear(self) -> None:
        self._jar.clear()

    def _matching(self, name: str, domain: str | None, path: str | None) -> Iterator[Cookie]:
        # Domains are case-insensitive, as in `RequestsCookies`.
        domain = None if domain is None else domain.lower()
        for cookie in self._jar:
            if cookie.name == name and domain in (None, cookie.domain) and path in (None, cookie.path):
                yield cookie


class FakeHTTPClient:
    """Backend-neutral HTTP client fake with explicit response registration."""

    def __init__(
        self,
        *,
        options: Mapping[str, Any] | None = None,
        tls_config: Mapping[str, Any] | None = None,
        cookies: Mapping[str, str] | None = None,
        should_bypass_proxy: bool | Callable[[str], bool] = False,
    ) -> None:
        self.options: dict[str, Any] = {
            'auth': None,
            'cert': None,
            # A real client always seeds these, and checks negotiate against the seeded values.
            'headers': get_default_headers(),
            'proxies': None,
            'timeout': (10.0, 10.0),
            'verify': True,
            'allow_redirects': True,
        }
        if options is not None:
            self.options.update(options)
        self.options['headers'] = dict(self.options.get('headers') or {})
        self.tls_config = {**TlsConfig().__dict__, **_snapshot_value(tls_config or {})}
        self.trust_env = True
        self.ignore_tls_warning = False
        self.persist_connections = False
        # Recorded only: responses are preset, so tests simulate the cap with `stream_error`.
        self.max_line_size: int | None = None
        self.closed = False
        self.cookies = FakeCookies()
        for name, value in (cookies or {}).items():
            self.cookies.set(name, value)
        # Shared with created clients so a setting changed after a check starts still reaches it.
        self._proxy_bypass: dict[str, bool | Callable[[str], bool]] = {'value': should_bypass_proxy}
        self.requests: list[RecordedRequest] = []
        self.created_clients: list[RecordedClient] = []
        self._responses: list[RegisteredResponse] = []

    def create_client(
        self,
        *,
        instance: Mapping[str, Any] | None = None,
        init_config: Mapping[str, Any] | None = None,
        remapper: Mapping[str, Any] | None = None,
        aia_chasing_max_depth: int | None = None,
    ) -> FakeHTTPClient:
        """Create an isolated client that shares registered responses, recorded requests and proxy bypass.

        The configuration is recorded in `created_clients`, not applied: the new client starts with defaults.
        """
        self.created_clients.append(
            RecordedClient(
                instance=instance or {},
                init_config=init_config or {},
                remapper=remapper or {},
                aia_chasing_max_depth=aia_chasing_max_depth,
            )
        )
        client = FakeHTTPClient()
        client.requests = self.requests
        client.created_clients = self.created_clients
        client._responses = self._responses
        client._proxy_bypass = self._proxy_bypass
        return client

    def register_response(
        self,
        method: str,
        url: str,
        response: HTTPResponse | Exception,
        *,
        match_options: Mapping[str, Any] | None = None,
        once: bool = False,
    ) -> None:
        """Answer every matching request; the latest registration wins.

        With `once=True`, answer one request instead, ahead of repeating registrations and in registration order.
        """
        self._responses.append(
            RegisteredResponse(
                method=method.upper(),
                url=url,
                outcome=response,
                match_options=_snapshot_options(match_options or {}),
                once=once,
            )
        )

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

    def get_header(self, name: str, default: str | None = None) -> str | None:
        return get_header_value(self.options['headers'], name, default)

    def set_header(self, name: str, value: str) -> None:
        set_header_value(self.options['headers'], name, value)

    def disable_auth(self) -> None:
        self.options['auth'] = SUPPRESSED_AUTH

    def close(self) -> None:
        self.closed = True
        self.cookies.clear()

    def get_cookie(self, name: str, default: str | None = None) -> str | None:
        try:
            return self.cookies.get(name, default)
        except HTTPCookieConflictError:
            return default

    def set_should_bypass_proxy(self, value: bool | Callable[[str], bool]) -> None:
        """Set what should_bypass_proxy returns, for this client and every client created from it."""
        self._proxy_bypass['value'] = value

    def should_bypass_proxy(self, url: str) -> bool:
        bypass = self._proxy_bypass['value']
        return bypass(url) if callable(bypass) else bypass

    def assert_requests(self, expected: Iterable[RecordedRequest]) -> None:
        expected_requests = list(expected)
        if self.requests != expected_requests:
            raise AssertionError(f'Expected recorded requests {expected_requests!r}, got {self.requests!r}.')

    def assert_has_request(self, expected: RecordedRequest) -> None:
        if expected not in self.requests:
            raise AssertionError(f'No recorded request matched {expected!r}. Recorded requests: {self.requests!r}.')

    def assert_all_responses_consumed(self) -> None:
        """Assert that every one-time registration was served."""
        pending = [registered for registered in self._responses if registered.once]
        if pending:
            noun = 'response was' if len(pending) == 1 else 'responses were'
            raise AssertionError(f'{len(pending)} registered {noun} not consumed: {pending!r}.')

    def _request(self, method: str, url: str, options: Mapping[str, Any]) -> HTTPResponse:
        request = RecordedRequest(method=method, url=url, options=options)
        self.requests.append(request)

        outcome = self._take_outcome(request)
        if isinstance(outcome, Exception):
            raise outcome

        persist = options.get('persist')
        if persist is None:
            persist = self.persist_connections
        if persist:
            # Like the real session, keep the cookies the server set.
            host = (urlsplit(url).hostname or '').lower()
            for name, value in outcome.cookies.items():
                self.cookies.set(name, value, domain=host)
        return outcome

    def _take_outcome(self, request: RecordedRequest) -> HTTPResponse | Exception:
        for index, registered in enumerate(self._responses):
            if registered.once and self._matches(registered, request):
                return self._responses.pop(index).outcome

        for registered in reversed(self._responses):
            if not registered.once and self._matches(registered, request):
                return registered.outcome

        raise AssertionError(
            f'No registered response matched {request.method} {request.url} with options {dict(request.options)!r}. '
            f'Registered responses: {self._responses!r}.'
        )

    @staticmethod
    def _matches(registered: RegisteredResponse, request: RecordedRequest) -> bool:
        return (
            registered.method == request.method
            and registered.url == request.url
            and all(
                request.options.get(name, OPTION_UNSET) == value for name, value in registered.match_options.items()
            )
        )


if TYPE_CHECKING:
    from datadog_checks.base.utils.http_protocol import HTTPClient

    client: HTTPClient = FakeHTTPClient()
    response: HTTPResponse = FakeHTTPResponse()
