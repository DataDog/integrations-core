# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import gc
import weakref

import mock
import pytest
import requests

from datadog_checks.base.stubs.http import FakeHTTPClient
from datadog_checks.base.utils.http import RequestsWrapper, UnixSocketRedirectError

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


class TestUnixSocketRedirects:
    @pytest.mark.parametrize(
        'location, persist',
        [
            pytest.param('unix://%2Fhost%2Fvar%2Frun%2Fdocker.sock/containers/create', False, id='per-request-session'),
            pytest.param(
                'UNIX://%2Fhost%2Fvar%2Frun%2Fdocker.sock/containers/create', True, id='shared-session-uppercase-scheme'
            ),
        ],
    )
    def test_http_redirect_to_unix_socket_is_refused(self, location, persist):
        transport = common.RequestsTransport()
        transport.respond(status_code=307, headers={'Location': f'{location}?token=hunter2'})
        http = RequestsWrapper({'persist_connections': persist}, {})
        create_session = RequestsWrapper._create_session

        with mock.patch.object(
            RequestsWrapper, '_create_session', lambda self: _mount_transport(create_session(self), transport)
        ):
            with pytest.raises(UnixSocketRedirectError) as excinfo:
                http.post('http://example.com/start?api_key=hunter2', data='{}')

        assert len(transport.requests) == 1
        assert transport.raw_responses[0].closed
        assert excinfo.value.response is None
        assert 'hunter2' not in str(excinfo.value)

    def test_malformed_redirect_releases_connection(self):
        transport = common.RequestsTransport()
        transport.respond(status_code=302, headers={'Location': 'https://[malformed/final'})
        http = RequestsWrapper({}, {})
        http.persist_connections = True
        _mount_transport(http.session, transport)

        with pytest.raises(ValueError):
            http.get('http://example.com/start')

        assert transport.raw_responses[0].released

    def test_per_request_session_is_freed_without_cyclic_gc(self):
        transport = common.RequestsTransport()
        transport.respond()
        http = RequestsWrapper({'persist_connections': False}, {})
        create_session = RequestsWrapper._create_session
        sessions = []

        def create_tracked_session(self):
            session = _mount_transport(create_session(self), transport)
            sessions.append(weakref.ref(session))
            return session

        gc_was_enabled = gc.isenabled()
        gc.disable()
        try:
            with mock.patch.object(RequestsWrapper, '_create_session', create_tracked_session):
                http.get('http://example.com/start')
            assert sessions[0]() is None
        finally:
            if gc_was_enabled:
                gc.enable()

    def test_unix_socket_redirect_is_returned_when_redirects_are_disabled(self):
        transport = common.RequestsTransport()
        transport.respond(
            status_code=302, content=b'moved', headers={'Location': 'unix://%2Fvar%2Frun%2Fdocker.sock/info'}
        )
        http = RequestsWrapper({'allow_redirects': False}, {})
        _mount_transport(http.session, transport)
        http.persist_connections = True

        response = http.get('http://example.com/start')

        assert response.status_code == 302
        assert response.content == b'moved'
        assert response.next is None
        assert len(transport.requests) == 1

    def test_redirect_between_unix_socket_urls_is_followed(self):
        transport = common.RequestsTransport()
        transport.respond(status_code=302, headers={'Location': 'unix://%2Fvar%2Frun%2Ftest.sock/final'})
        transport.respond()
        http = RequestsWrapper({}, {})
        _mount_transport(http.session, transport)

        response = http.get('unix:///var/run/test.sock/start')

        assert response.status_code == 200
        assert [request.url for request in transport.requests] == [
            'unix://%2Fvar%2Frun%2Ftest.sock/start',
            'unix://%2Fvar%2Frun%2Ftest.sock/final',
        ]


def _mount_transport(session: requests.Session, transport: common.RequestsTransport) -> requests.Session:
    session.mount('http://', transport)
    session.mount('unix://', transport)
    return session


class TestCookies:
    @pytest.fixture(
        params=[pytest.param(lambda: RequestsWrapper({}, {}), id='requests'), pytest.param(FakeHTTPClient, id='fake')]
    )
    def http(self, request: pytest.FixtureRequest) -> RequestsWrapper | FakeHTTPClient:
        return request.param()

    def test_deprecated_get_cookie_keeps_returning_the_default_on_conflict(self, http):
        # `cookies.get` raises on ambiguity; `get_cookie` must keep its 38.11.0 behavior so it is not a breaking change.
        http.cookies.set('csrftoken', 'abc123', domain='example.com')
        http.cookies.set('dup', 'a', domain='a.example.com')
        http.cookies.set('dup', 'b', domain='b.example.com')

        assert http.get_cookie('csrftoken') == 'abc123'
        assert http.get_cookie('missing', 'fallback') == 'fallback'
        assert http.get_cookie('dup', 'fallback') == 'fallback'

    def test_cookies_read_the_session_jar(self):
        http = RequestsWrapper({}, {})
        http.session.cookies.set('csrftoken', 'abc123')

        assert http.cookies.get('csrftoken') == 'abc123'

    def test_persisted_cookies_reach_requests_until_cleared(self):
        transport = common.RequestsTransport()
        for _ in range(3):
            transport.respond()
        http = common.create_requests_client(transport)

        http.cookies.set('session', 'abc', domain='example.com')
        http.get('http://example.com/')
        http.get('http://api.example.com/')
        http.cookies.clear()
        http.get('http://example.com/')

        assert [request.headers.get('Cookie') for request in transport.requests] == ['session=abc', 'session=abc', None]

    def test_close_discards_persisted_cookies(self, http):
        http.cookies.set('session', 'abc', domain='example.com')

        http.close()

        assert http.cookies.get('session') is None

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
