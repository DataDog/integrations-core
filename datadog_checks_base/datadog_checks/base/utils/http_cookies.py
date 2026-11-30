# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Backend-neutral cookie access over the standard library cookie jar.

`requests` and `httpx` both persist cookies in an `http.cookiejar.CookieJar`, so one adapter serves every backend
and the test fake. Storage, expiry and the rules for which requests receive a cookie stay in the standard library.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from copy import copy
from http.cookiejar import Cookie, CookieJar

from datadog_checks.base.utils.http_exceptions import HTTPCookieConflictError

__all__ = ['JarCookies']


class JarCookies:
    """Implements `HTTPCookies` over the jar returned by `get_jar`."""

    def __init__(self, get_jar: Callable[[], CookieJar]) -> None:
        # Resolved on every call so the adapter follows a client that replaces its session, for example on close.
        self._get_jar = get_jar

    def get(
        self, name: str, default: str | None = None, *, domain: str | None = None, path: str | None = None
    ) -> str | None:
        matches = list(self._matching(self._get_jar(), name, domain, path))
        if len(matches) > 1:
            raise HTTPCookieConflictError(f'Multiple cookies named {name!r} match; pass `domain` or `path`.')
        if not matches or matches[0].value is None:
            return default
        return matches[0].value

    def set(self, name: str, value: str, *, domain: str = '', path: str = '/') -> None:
        jar = self._get_jar()
        existing = next(
            (cookie for cookie in self._matching(jar, name, domain, path) if not cookie.is_expired()),
            None,
        )
        if existing is not None:
            # Keep attributes such as `secure` and the expiry, so an update cannot downgrade a server cookie.
            cookie = copy(existing)
            cookie.value = value
        else:
            # Defaults of `requests.cookies.create_cookie` and `httpx.Cookies.set`, minus their `HttpOnly` marker:
            # only browsers act on it.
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
                rfc2109=False,
            )
        jar.set_cookie(cookie)

    def delete(self, name: str, *, domain: str | None = None, path: str | None = None) -> None:
        jar = self._get_jar()
        # Collect first: removing cookies while iterating the jar mutates it.
        for cookie in list(self._matching(jar, name, domain, path)):
            jar.clear(cookie.domain, cookie.path, cookie.name)

    def clear(self) -> None:
        self._get_jar().clear()

    @staticmethod
    def _matching(jar: CookieJar, name: str, domain: str | None, path: str | None) -> Iterator[Cookie]:
        for cookie in jar:
            if cookie.name == name and domain in (None, cookie.domain) and path in (None, cookie.path):
                yield cookie
