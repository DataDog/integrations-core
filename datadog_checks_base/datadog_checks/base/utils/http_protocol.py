# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Provisional backend-neutral HTTP interfaces.

Coordinate member and semantic changes across implementations until a second backend implements the protocols.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType
from typing import Any, Protocol, TypedDict, Unpack


class HTTPHeaders(Mapping[str, str]):
    """Immutable, case-insensitive HTTP headers."""

    __slots__ = ('_values',)

    def __init__(self, headers: Mapping[str, str]) -> None:
        values = {name.lower(): (name, value) for name, value in headers.items()}
        self._values = MappingProxyType(values)

    def __getitem__(self, name: str) -> str:
        return self._values[name.lower()][1]

    def __iter__(self) -> Iterator[str]:
        return (name for name, _ in self._values.values())

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        return f'{type(self).__name__}({dict(self)!r})'


class HTTPRequest(Protocol):
    @property
    def method(self) -> str | None: ...

    @property
    def url(self) -> str | None: ...

    @property
    def headers(self) -> Mapping[str, str]: ...


@dataclass(frozen=True, slots=True)
class HTTPRequestSnapshot:
    """Backend-neutral request metadata captured when an HTTP error occurs."""

    method: str | None
    url: str | None
    headers: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, 'headers', HTTPHeaders(self.headers))


class HTTPResponse(Protocol):
    @property
    def status_code(self) -> int: ...
    @property
    def content(self) -> bytes: ...
    @property
    def text(self) -> str: ...
    @property
    def headers(self) -> Mapping[str, str]:
        """Case-insensitive headers whose iteration casing is backend-defined."""
        ...

    @property
    def encoding(self) -> str | None: ...
    @encoding.setter
    def encoding(self, value: str | None) -> None: ...
    @property
    def elapsed(self) -> timedelta: ...
    @property
    def cookies(self) -> Mapping[str, str]: ...
    @property
    def links(self) -> Mapping[str, Mapping[str, str]]: ...
    @property
    def url(self) -> str: ...
    @property
    def history(self) -> Sequence[HTTPResponse]: ...
    @property
    def ok(self) -> bool: ...
    @property
    def reason(self) -> str: ...

    def json(self, **kwargs: Any) -> Any: ...
    def raise_for_status(self) -> None: ...
    def close(self) -> None: ...
    def get_peer_cert(self, binary_form: bool = False) -> bytes | dict | None:
        """Return None for plain HTTP or a released connection."""
        ...

    def iter_content(self, chunk_size: int | None = None, decode_unicode: bool = False) -> Iterator[bytes | str]: ...
    def iter_lines(self, chunk_size: int | None = None, decode_unicode: bool = False) -> Iterator[bytes | str]:
        """Iterate the body line by line, with requests-compatible line boundaries."""
        ...

    def __enter__(self) -> HTTPResponse: ...
    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool | None: ...
    def __iter__(self) -> Iterator[bytes | str]: ...


class HTTPRequestOptions(TypedDict, total=False):
    params: Mapping[str, Any] | None
    """Query parameters appended to the request URL."""
    headers: Mapping[str, str] | None
    """Headers for this request. Values override configured client headers with matching names."""
    data: Any
    """Request body encoded according to the value's type."""
    json: Any
    """JSON-serializable request body."""
    auth: Any
    """Authentication applied to the request."""
    cookies: Mapping[str, str] | None
    """Cookies sent with the request."""
    timeout: float | tuple[float, float] | None
    """Timeout in seconds, or separate connect and read timeouts."""
    allow_redirects: bool
    """Whether the request should follow redirects."""
    verify: bool | str | None
    """Whether to verify TLS, or the path to a CA bundle."""
    cert: str | tuple[str, str] | None
    """Client certificate, optionally paired with its private key."""
    proxies: Mapping[str, str] | None
    """Proxy URLs keyed by scheme for this request. Omit to use the client's proxy settings.

    When set, including to `None`, the client's `no_proxy` list is ignored, and for schemes the mapping does not name,
    environment proxy variables, when trusted, take precedence over the configured proxies and `skip_proxy`.
    """
    extra_headers: Mapping[str, str]
    """Headers merged after configured and per-request headers."""
    stream: bool
    """Whether response body consumption should be deferred."""
    persist: bool
    """Whether this request should use the persistent client."""


class HTTPClient(Protocol):
    options: dict[str, Any]
    """Default request options. Per-request options override them.

    Values use the format of `requests`, the current backend: `timeout` is `(connect, read)` and basic `auth` is
    `(username, password)`. Removing a value here does not remove it from an open session, except for headers
    deleted from `options['headers']` in place. Use `disable_auth()` to stop sending credentials.
    """

    tls_config: dict[str, Any]
    """TLS settings for callers that build their own SSL context.

    Keys are the instance's `tls_*` options, such as `tls_verify`, with defaults and remapper aliases applied.
    """

    trust_env: bool

    ignore_tls_warning: bool

    persist_connections: bool

    max_line_size: int | None
    """Longest line, in bytes, allowed when reading a streamed response body, or `None` for no limit.

    Reading a longer line raises `HTTPClientLineTooLongError`.
    """

    def get(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        """Perform a GET request using `HTTPRequestOptions`."""
        ...

    def post(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        """Perform a POST request using `HTTPRequestOptions`."""
        ...

    def head(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        """Perform a HEAD request using `HTTPRequestOptions`."""
        ...

    def put(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        """Perform a PUT request using `HTTPRequestOptions`."""
        ...

    def patch(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        """Perform a PATCH request using `HTTPRequestOptions`."""
        ...

    def delete(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        """Perform a DELETE request using `HTTPRequestOptions`."""
        ...

    def options_method(self, url: str, **options: Unpack[HTTPRequestOptions]) -> HTTPResponse:
        """Perform an OPTIONS request using `HTTPRequestOptions`; suffixed to avoid the defaults attribute."""
        ...

    def get_header(self, name: str, default: str | None = None) -> str | None:
        """Return the wire value using case-insensitive lookup."""
        ...

    def set_header(self, name: str, value: str) -> None:
        """Replace every case-insensitive match with one header under the first matching spelling."""
        ...

    def disable_auth(self) -> None:
        """Suppress configured `auth` and .netrc credentials, preserving other environment settings.

        Does not suppress `auth_token` handling or an `Authorization` entry in `headers`.
        """
        ...

    def close(self) -> None:
        """Close connections and discard all persisted cookies."""
        ...

    def get_cookie(
        self, name: str, default: str | None = None, *, domain: str | None = None, path: str | None = None
    ) -> str | None:
        """Read a persisted cookie, or return the default if zero or multiple cookies match.

        Domain and path match the stored cookie scope exactly, with case-insensitive domain matching.
        Omit either selector to allow any value for it.
        """
        ...

    def set_cookie(self, name: str, value: str, *, domain: str, path: str = '/', secure: bool = True) -> None:
        """Set the value of a persisted cookie for the given name, domain, and path.

        Unexpired cookies keep their attributes. An expired cookie is treated as absent.
        New cookies are HTTPS-only by default. Pass `secure=False` to allow sending a new
        cookie over HTTP.

        Use a multi-label ASCII DNS name or an IPv4 address. Use ASCII IDNA form for
        internationalized names. Unsupported domains, including IPv6 literals, single-label
        hostnames, and two-label `.local` domains, raise `ValueError`.
        A new cookie set for a DNS domain can also be sent to its subdomains, even when
        the domain has no leading dot.

        Pass the request path starting with `/`, with any required percent-encoding already applied.
        """
        ...

    def delete_cookie(self, name: str, *, domain: str | None = None, path: str | None = None) -> None:
        """Delete every persisted cookie with this name that matches the supplied domain and path.

        Domain and path match as in `get_cookie`. If no cookies match, do nothing.
        """
        ...

    def clear_cookies(self) -> None:
        """Delete all persisted cookies without closing the client."""
        ...

    def should_bypass_proxy(self, url: str) -> bool: ...
