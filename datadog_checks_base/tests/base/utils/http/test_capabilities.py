# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from time import time

import mock
import pytest
import requests

from datadog_checks.base.stubs.http import FakeHTTPClient
from datadog_checks.base.utils.http import RequestsWrapper

from . import common
from .common import get_wire_headers

pytestmark = [pytest.mark.unit]


class TestClose:
    def test_close_closes_underlying_session(self):
        transport = common.RequestsTransport()
        http = common.create_requests_client(transport)

        http.close()

        assert transport.closed

    def test_request_succeeds_after_close(self):
        first_transport = common.RequestsTransport()
        first_transport.respond()
        http = RequestsWrapper({}, {})
        http.persist_connections = True
        first = http.session
        first.mount('http://', first_transport)
        http.get('http://example.com')
        http.close()

        second_transport = common.RequestsTransport()
        second_transport.respond()
        second = http.session
        second.mount('http://', second_transport)
        http.get('http://example.com')

        assert len(first_transport.requests) == 1
        assert len(second_transport.requests) == 1
        assert second is not first


class TestDisableAuth:
    @pytest.mark.parametrize('existing_session', [False, True], ids=['fresh-session', 'existing-session'])
    def test_disable_auth_overrides_config_basic_auth(self, existing_session):
        http = RequestsWrapper({'username': 'user', 'password': 'pass'}, {})
        if existing_session:
            assert get_wire_headers(http)['Authorization'] == 'Basic dXNlcjpwYXNz'

        http.disable_auth()

        assert 'Authorization' not in get_wire_headers(http)
        assert 'Authorization' not in get_wire_headers(http, auth=None)

    def test_disable_auth_preserves_trust_env(self):
        http = RequestsWrapper({}, {})
        http.disable_auth()
        assert http.trust_env is True

    def test_netrc_header_injected_without_disable_auth(self):
        transport = common.RequestsTransport()
        transport.respond()
        http = common.create_requests_client(transport)
        http.options['auth'] = None

        with mock.patch('requests.sessions.get_netrc_auth', return_value=('netrc-user', 'netrc-pass')):
            http.get('http://example.com')

        assert 'Authorization' in transport.requests[0].headers

    def test_disable_auth_suppresses_netrc_header(self):
        transport = common.RequestsTransport()
        transport.respond()
        http = common.create_requests_client(transport)

        with mock.patch('requests.sessions.get_netrc_auth', return_value=('netrc-user', 'netrc-pass')):
            http.disable_auth()
            http.get('http://example.com')

        assert 'Authorization' not in transport.requests[0].headers

    @pytest.mark.parametrize(
        'location',
        [
            pytest.param('/final', id='same-host'),
            pytest.param('http://redirect.example/final', id='cross-host'),
        ],
    )
    def test_disable_auth_suppresses_netrc_header_after_redirect(self, location):
        transport = common.RequestsTransport()
        transport.respond(status_code=302, headers={'Location': location})
        transport.respond()
        http = RequestsWrapper({}, {})
        http.persist_connections = True
        http.session.mount('http://', transport)

        with mock.patch('requests.sessions.get_netrc_auth', return_value=('netrc-user', 'netrc-pass')):
            http.disable_auth()
            http.get('http://example.com/start')

        assert len(transport.requests) == 2
        assert all('Authorization' not in request.headers for request in transport.requests)

    def test_disable_auth_suppresses_netrc_header_after_redirect_with_injected_session(self):
        transport = common.RequestsTransport()
        transport.respond(status_code=302, headers={'Location': '/final'})
        transport.respond()
        http = common.create_requests_client(transport)

        with mock.patch('requests.sessions.get_netrc_auth', return_value=('netrc-user', 'netrc-pass')):
            http.disable_auth()
            http.get('http://example.com/start')

        assert len(transport.requests) == 2
        assert all('Authorization' not in request.headers for request in transport.requests)


class TestCookies:
    @pytest.fixture(params=['requests', 'fake'])
    def client(self, request: pytest.FixtureRequest) -> RequestsWrapper | FakeHTTPClient:
        if request.param == 'fake':
            return FakeHTTPClient()
        return RequestsWrapper({}, {}, agnostic=True)

    def test_get_cookie_missing_returns_default(self):
        http = RequestsWrapper({}, {})
        assert http.get_cookie('missing') is None
        assert http.get_cookie('missing', 'fallback') == 'fallback'

    def test_get_cookie_returns_value(self):
        http = RequestsWrapper({}, {})
        http.session.cookies.set('csrftoken', 'abc123')
        value = http.get_cookie('csrftoken')
        assert value == 'abc123'
        assert isinstance(value, str)

    def test_get_cookie_conflict_returns_default(self):
        http = RequestsWrapper({}, {})
        http.session.cookies.set('dup', 'a', domain='a.example.com')
        http.session.cookies.set('dup', 'b', domain='b.example.com')
        assert http.get_cookie('dup', 'fallback') == 'fallback'

    def test_set_and_delete_scoped_cookies(self, client: RequestsWrapper | FakeHTTPClient):
        client.set_cookie('session', 'one', domain='a.example.com')
        client.set_cookie('session', 'two', domain='a.example.com', path='/admin')
        client.set_cookie('session', 'three', domain='b.example.com')
        client.set_cookie('theme', 'dark', domain='a.example.com')
        assert client.get_cookie('session', 'ambiguous', domain='a.example.com') == 'ambiguous'

        client.set_cookie('session', 'updated', domain='A.EXAMPLE.COM')
        assert client.get_cookie('session', domain='A.EXAMPLE.COM', path='/') == 'updated'
        assert client.get_cookie('session', domain='a.example.com', path='/admin') == 'two'

        client.delete_cookie('session', domain='A.EXAMPLE.COM', path='/')
        client.delete_cookie('session', domain='a.example.com', path='/')
        assert client.get_cookie('session', domain='a.example.com') == 'two'
        assert client.get_cookie('session', domain='b.example.com') == 'three'

        client.delete_cookie('session')
        assert client.get_cookie('session', domain='a.example.com', path='/admin') is None
        assert client.get_cookie('session', domain='b.example.com', path='/') is None
        assert client.get_cookie('theme') == 'dark'

    @pytest.mark.parametrize(
        ('stored_domain', 'domain'), [('.example.com', 'example.com'), ('example.com', '.EXAMPLE.COM')]
    )
    def test_set_cookie_updates_a_cookie_stored_with_or_without_a_leading_dot(
        self, client: RequestsWrapper | FakeHTTPClient, stored_domain: str, domain: str
    ):
        client.set_cookie('session', 'old', domain=stored_domain)

        client.set_cookie('session', 'new', domain=domain)

        assert client.get_cookie('session') == 'new'

    def test_set_cookie_updates_every_cookie_in_the_scope(self):
        http = RequestsWrapper({}, {}, agnostic=True)
        # A server can issue both: `Domain=example.com` is stored with a leading dot, a host-only cookie without one.
        http.session.cookies.set('session', 'old', domain='.example.com')
        http.session.cookies.set('session', 'old', domain='example.com')

        http.set_cookie('session', 'new', domain='example.com')

        assert sorted((cookie.domain, cookie.value) for cookie in http.session.cookies) == [
            ('.example.com', 'new'),
            ('example.com', 'new'),
        ]

    def test_clear_cookies_removes_all_scopes(self, client: RequestsWrapper | FakeHTTPClient):
        client.set_cookie('session', 'abc', domain='a.example.com')
        client.set_cookie('csrf', 'xyz', domain='b.example.com', path='/login')

        client.clear_cookies()

        assert client.get_cookie('session') is None
        assert client.get_cookie('csrf') is None

    @pytest.mark.parametrize(
        'domain, error',
        [
            ('', 'Cookie domain must be non-empty'),
            ('localhost', 'single-label hostnames'),
            ('.localhost', 'single-label hostnames'),
            ('192.0.2.10', 'IPv4 addresses'),
            ('.192.0.2.10.', 'IPv4 addresses'),
            ('192.2.10', 'IPv4 addresses'),
            ('0300.0.2.10', 'IPv4 addresses'),
            ('0XC0.0.2.10', 'IPv4 addresses'),
            ('3221225994', 'IPv4 addresses'),
            ('::1', 'ASCII DNS name'),
            ('[::1]', 'ASCII DNS name'),
            ('bücher.example', 'ASCII DNS name'),
            ('example.com:443', 'ASCII DNS name'),
            ('printer.local', r'two-label \.local domains'),
            ('.PRINTER.LOCAL', r'two-label \.local domains'),
        ],
    )
    def test_set_cookie_rejects_unsupported_domains(
        self, client: RequestsWrapper | FakeHTTPClient, domain: str, error: str
    ):
        client.set_cookie('session', 'original', domain='example.com')

        with pytest.raises(ValueError, match=error):
            client.set_cookie('session', 'abc', domain=domain)

        assert client.get_cookie('session') == 'original'

    @pytest.mark.parametrize(
        'domain, error',
        [('printer.local', r'two-label \.local domains'), ('192.0.2.10', 'IPv4 addresses')],
    )
    def test_set_cookie_rejects_replacing_a_cookie_in_an_unsupported_domain(self, domain: str, error: str):
        http = RequestsWrapper({}, {}, agnostic=True)
        http.session.cookies.set('session', 'original', domain=domain)

        with pytest.raises(ValueError, match=error):
            http.set_cookie('session', 'updated', domain=domain)
        assert http.get_cookie('session', domain=domain) == 'original'

    @pytest.mark.parametrize(
        ('name', 'value', 'expected_value', 'invalid_field'),
        [
            ('session id', 'sample', None, 'name'),
            ('new', 'sample;extra', None, 'value'),
            ('session', 'sample\nvalue', 'original', 'value'),
        ],
    )
    def test_set_cookie_rejects_invalid_input_without_changing_the_store(
        self,
        client: RequestsWrapper | FakeHTTPClient,
        name: str,
        value: str,
        expected_value: str | None,
        invalid_field: str,
    ):
        client.set_cookie('session', 'original', domain='example.com')

        with pytest.raises(ValueError) as error:
            client.set_cookie(name, value, domain='example.com')

        assert str(error.value) == f'Invalid cookie {invalid_field}'
        assert client.get_cookie(name, domain='example.com') == expected_value

    @pytest.mark.parametrize('value', ['', 'YWJjZA==', '"abc"'])
    def test_set_cookie_sends_valid_values(self, value: str):
        http = RequestsWrapper({}, {}, agnostic=True)
        http.set_cookie('session-id', value, domain='example.com', secure=False)

        assert get_wire_headers(http).get('Cookie') == f'session-id={value}'

    @pytest.mark.parametrize(
        ('domain', 'host'),
        [
            ('example.com', 'example.com'),
            ('xn--bcher-kva.example', 'bücher.example'),
            ('.printer.lab.local', 'printer.lab.local'),
        ],
    )
    def test_new_cookie_is_https_only_by_default(self, domain: str, host: str):
        http = RequestsWrapper({}, {}, agnostic=True)
        http.set_cookie('session', 'abc', domain=domain)

        https_request = http.session.prepare_request(requests.Request('GET', f'https://{host}/'))
        http_request = http.session.prepare_request(requests.Request('GET', f'http://{host}/'))

        assert https_request.headers['Cookie'] == 'session=abc'
        assert 'Cookie' not in http_request.headers

    def test_updating_a_cookie_preserves_its_attributes(self):
        http = RequestsWrapper({}, {}, agnostic=True)
        expires = int(time()) + 3600
        cookie = requests.cookies.create_cookie(
            'session', 'original', domain='example.com', secure=True, expires=expires
        )
        cookie.domain_specified = False
        http.session.cookies.set_cookie(cookie)

        http.set_cookie('session', 'updated', domain='EXAMPLE.COM', secure=False)

        (updated_cookie,) = http.session.cookies
        assert updated_cookie.value == 'updated'
        assert updated_cookie.secure
        assert updated_cookie.expires == expires
        assert not updated_cookie.domain_specified

    def test_replacing_an_expired_cookie_sends_the_new_value(self):
        http = RequestsWrapper({}, {}, agnostic=True)
        http.session.cookies.set('session', 'expired', domain='example.com', expires=1)

        http.set_cookie('session', 'fresh', domain='example.com', secure=False)

        assert get_wire_headers(http).get('Cookie') == 'session=fresh'

    def test_cookie_updates_reach_subsequent_requests(self):
        transport = common.RequestsTransport()
        transport.respond()
        transport.respond()
        transport.respond()
        transport.respond()
        http = common.create_requests_client(transport)
        url = 'http://example.com/admin'

        http.set_cookie('session', 'original', domain='example.com', path='/admin', secure=False)
        http.get(url)
        http.set_cookie('session', 'updated', domain='example.com', path='/admin')
        http.get('http://example.com/public')
        http.get(url)
        http.clear_cookies()
        http.get(url)

        assert [request.headers.get('Cookie') for request in transport.requests] == [
            'session=original',
            None,
            'session=updated',
            None,
        ]
        assert not transport.closed

    def test_per_request_cookies_reach_the_request(self):
        http = RequestsWrapper({}, {})

        wire_headers = get_wire_headers(http, cookies={'proxy': 'approved'})

        assert wire_headers['Cookie'] == 'proxy=approved'


class TestTrustEnv:
    def test_trust_env_defaults_to_true(self):
        http = RequestsWrapper({}, {})
        assert http.trust_env is True

    def test_trust_env_propagates_to_existing_session(self):
        http = RequestsWrapper({}, {})
        session = http.session
        http.trust_env = False
        assert http.trust_env is False
        assert session.trust_env is False

    def test_trust_env_applies_to_new_session(self):
        http = RequestsWrapper({}, {})
        http.trust_env = False
        assert http.session.trust_env is False

    def test_trust_env_adopts_injected_session(self):
        session = requests.Session()
        session.trust_env = False
        http = RequestsWrapper({}, {}, session=session)
        assert http.trust_env is False

    def test_trust_env_defaults_true_when_injected_session_lacks_attribute(self):
        http = RequestsWrapper({}, {}, session=mock.Mock(spec=[]))
        assert http.trust_env is True
