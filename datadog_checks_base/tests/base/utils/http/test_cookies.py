# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from http.cookiejar import CookieJar
from time import time

import pytest
from requests.cookies import create_cookie

from datadog_checks.base.utils.http_cookies import JarCookies
from datadog_checks.base.utils.http_exceptions import HTTPCookieConflictError


@pytest.fixture
def jar() -> CookieJar:
    return CookieJar()


@pytest.fixture
def cookies(jar: CookieJar) -> JarCookies:
    return JarCookies(lambda: jar)


def test_set_creates_then_updates_the_same_cookie(jar: CookieJar, cookies: JarCookies):
    cookies.set('session', 'one', domain='example.com')
    cookies.set('session', 'two', domain='example.com')

    assert cookies.get('session') == 'two'
    assert len(jar) == 1


def test_get_returns_default_when_no_cookie_matches(cookies: JarCookies):
    cookies.set('session', 'abc', domain='example.com')

    assert cookies.get('missing', 'fallback') == 'fallback'
    assert cookies.get('session', 'fallback', domain='other.example') == 'fallback'


def test_get_raises_on_ambiguity_until_narrowed(cookies: JarCookies):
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
        pytest.param({}, {('theme', 'a.example.com', '/')}, id='by-name'),
        pytest.param(
            {'domain': 'a.example.com'},
            {('session', 'b.example.com', '/'), ('theme', 'a.example.com', '/')},
            id='by-domain',
        ),
        pytest.param(
            {'domain': 'a.example.com', 'path': '/admin'},
            {('session', 'a.example.com', '/'), ('session', 'b.example.com', '/'), ('theme', 'a.example.com', '/')},
            id='by-domain-and-path',
        ),
    ],
)
def test_delete_removes_only_matching_cookies(jar: CookieJar, cookies: JarCookies, selector, remaining):
    cookies.set('session', 'a', domain='a.example.com')
    cookies.set('session', 'admin', domain='a.example.com', path='/admin')
    cookies.set('session', 'b', domain='b.example.com')
    cookies.set('theme', 'dark', domain='a.example.com')

    cookies.delete('session', **selector)

    assert {(cookie.name, cookie.domain, cookie.path) for cookie in jar} == remaining


def test_delete_without_a_match_is_a_noop(jar: CookieJar, cookies: JarCookies):
    cookies.set('session', 'abc', domain='example.com')

    cookies.delete('missing')

    assert len(jar) == 1


def test_clear_removes_every_cookie(jar: CookieJar, cookies: JarCookies):
    cookies.set('session', 'abc', domain='a.example.com')
    cookies.set('csrftoken', 'xyz', domain='b.example.com', path='/login')

    cookies.clear()

    assert len(jar) == 0


def test_updating_a_server_cookie_keeps_its_attributes(jar: CookieJar, cookies: JarCookies):
    expires = int(time()) + 3600
    jar.set_cookie(create_cookie('session', 'original', domain='example.com', secure=True, expires=expires))

    cookies.set('session', 'updated', domain='example.com')

    (cookie,) = jar
    assert (cookie.value, cookie.secure, cookie.expires) == ('updated', True, expires)


def test_setting_over_an_expired_cookie_creates_a_live_one(jar: CookieJar, cookies: JarCookies):
    jar.set_cookie(create_cookie('session', 'expired', domain='example.com', expires=1))

    cookies.set('session', 'fresh', domain='example.com')

    (cookie,) = jar
    assert cookie.value == 'fresh'
    assert not cookie.is_expired()


def test_follows_the_jar_the_getter_returns():
    jars = [CookieJar()]
    cookies = JarCookies(lambda: jars[-1])
    cookies.set('session', 'abc', domain='example.com')

    jars.append(CookieJar())

    assert cookies.get('session') is None
