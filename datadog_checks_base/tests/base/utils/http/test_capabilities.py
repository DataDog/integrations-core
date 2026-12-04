# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import gc
import weakref

import mock
import pytest
import requests

from datadog_checks.base.utils.http import RequestsWrapper, UnixSocketRedirectError

from . import common

pytestmark = [pytest.mark.unit]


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
