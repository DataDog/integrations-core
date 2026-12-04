# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from time import time

import pytest
from requests.cookies import RequestsCookieJar, create_cookie

from datadog_checks.base.stubs.http import FakeCookies
from datadog_checks.base.utils.http_exceptions import HTTPCookieConflictError
from datadog_checks.base.utils.http_protocol import HTTPCookies
from datadog_checks.base.utils.requests_adapter import RequestsCookies


def requests_cookies() -> HTTPCookies:
    jar = RequestsCookieJar()
    return RequestsCookies(lambda: jar)


# Every implementation of `HTTPCookies` must pass these, so the fake keeps behaving like the real client.
@pytest.fixture(params=[pytest.param(requests_cookies, id='requests'), pytest.param(FakeCookies, id='fake')])
def cookies(request: pytest.FixtureRequest) -> HTTPCookies:
    return request.param()


def test_set_creates_then_updates_the_same_cookie(cookies: HTTPCookies):
    cookies.set('session', 'one', domain='example.com')
    cookies.set('session', 'two', domain='example.com')

    assert cookies.get('session') == 'two'


def test_get_returns_default_when_no_cookie_matches(cookies: HTTPCookies):
    cookies.set('session', 'abc', domain='example.com')

    assert cookies.get('missing', 'fallback') == 'fallback'
    assert cookies.get('session', 'fallback', domain='other.example') == 'fallback'


def test_get_raises_on_ambiguity_until_narrowed(cookies: HTTPCookies):
    cookies.set('session', 'a', domain='a.example.com')
    cookies.set('session', 'b', domain='b.example.com')
    cookies.set('session', 'admin', domain='a.example.com', path='/admin')

    with pytest.raises(HTTPCookieConflictError):
        cookies.get('session')
    with pytest.raises(HTTPCookieConflictError):
        cookies.get('session', domain='a.example.com')
    assert cookies.get('session', domain='a.example.com', path='/') == 'a'
    assert cookies.get('session', domain='b.example.com') == 'b'


@pytest.mark.parametrize(
    'selector, remaining',
    [
        pytest.param({}, set(), id='by-name'),
        pytest.param({'domain': 'a.example.com'}, {('b.example.com', '/')}, id='by-domain'),
        pytest.param(
            {'domain': 'a.example.com', 'path': '/admin'},
            {('a.example.com', '/'), ('b.example.com', '/')},
            id='by-domain-and-path',
        ),
    ],
)
def test_delete_removes_only_matching_cookies(cookies: HTTPCookies, selector, remaining):
    scopes = [('a.example.com', '/'), ('a.example.com', '/admin'), ('b.example.com', '/')]
    for domain, path in scopes:
        cookies.set('session', 'value', domain=domain, path=path)
    cookies.set('theme', 'dark', domain='a.example.com')

    cookies.delete('session', **selector)

    assert {scope for scope in scopes if cookies.get('session', domain=scope[0], path=scope[1])} == remaining
    assert cookies.get('theme') == 'dark'


def test_delete_without_a_match_is_a_noop(cookies: HTTPCookies):
    cookies.set('session', 'abc', domain='example.com')

    cookies.delete('missing')

    assert cookies.get('session') == 'abc'


def test_domains_match_case_insensitively(cookies: HTTPCookies):
    cookies.set('session', 'one', domain='Example.COM')
    cookies.set('session', 'two', domain='EXAMPLE.com')

    assert cookies.get('session', domain='example.com') == 'two'

    cookies.delete('session', domain='EXAMPLE.COM')

    assert cookies.get('session') is None


def test_clear_removes_every_cookie(cookies: HTTPCookies):
    cookies.set('session', 'abc', domain='a.example.com')
    cookies.set('csrftoken', 'xyz', domain='b.example.com', path='/login')

    cookies.clear()

    assert cookies.get('session') is None
    assert cookies.get('csrftoken') is None


class TestRequestsCookies:
    """Behavior that depends on cookies only a server sets, which the fake cannot create."""

    def test_updating_a_server_cookie_keeps_its_attributes(self):
        jar = RequestsCookieJar()
        expires = int(time()) + 3600
        jar.set_cookie(create_cookie('session', 'original', domain='example.com', secure=True, expires=expires))

        RequestsCookies(lambda: jar).set('session', 'updated', domain='example.com')

        (cookie,) = jar
        assert (cookie.value, cookie.secure, cookie.expires) == ('updated', True, expires)

    def test_updating_with_other_domain_casing_keeps_secure(self):
        # Regression: an exact domain match missed the cookie and replaced it without `secure`.
        jar = RequestsCookieJar()
        jar.set_cookie(create_cookie('token', 'old', domain='example.com', secure=True, expires=int(time()) + 3600))

        RequestsCookies(lambda: jar).set('token', 'new', domain='EXAMPLE.COM')

        (cookie,) = jar
        assert (cookie.value, cookie.secure) == ('new', True)

    def test_setting_over_an_expired_cookie_creates_a_live_one(self):
        jar = RequestsCookieJar()
        jar.set_cookie(create_cookie('session', 'expired', domain='example.com', expires=1))

        RequestsCookies(lambda: jar).set('session', 'fresh', domain='example.com')

        (cookie,) = jar
        assert cookie.value == 'fresh'
        assert not cookie.is_expired()

    def test_follows_the_jar_the_getter_returns(self):
        jars = [RequestsCookieJar()]
        cookies = RequestsCookies(lambda: jars[-1])
        cookies.set('session', 'abc', domain='example.com')

        jars.append(RequestsCookieJar())

        assert cookies.get('session') is None
