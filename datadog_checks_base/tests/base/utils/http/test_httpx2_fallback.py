# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import errno
import socket
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx2
import pytest
import requests
from pytest_mock import MockerFixture

from datadog_checks.base.utils.http import create_http_client
from datadog_checks.base.utils.http_exceptions import HTTPClientConnectionError

from . import test_backend_contract

endpoint = test_backend_contract.endpoint

pytestmark = pytest.mark.unit


def test_refused_tcp_connection_falls_back_once_without_ambient_auth_or_proxy(
    endpoint: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
):
    netrc = tmp_path / 'netrc'
    netrc.write_text('machine 127.0.0.1 login ambient password fixture', encoding='ascii')
    monkeypatch.setenv('NETRC', str(netrc))
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:1')
    monkeypatch.delenv('NO_PROXY', raising=False)
    monkeypatch.delenv('no_proxy', raising=False)
    connect = socket.create_connection
    with socket.socket() as unused:
        unused.bind(('127.0.0.1', 0))
        unused_address = unused.getsockname()
    refused = False

    def fail_first_connect(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
        nonlocal refused
        if not refused:
            refused = True
            address = unused_address
        return connect(address, *args, **kwargs)

    mocker.patch.object(socket, 'create_connection', side_effect=fail_first_connect)
    fallback = mocker.spy(requests.adapters.HTTPAdapter, 'send')
    native = mocker.spy(httpx2.HTTPTransport, 'handle_request')
    with closing(
        create_http_client({'skip_proxy': True, 'allow_redirects': False}, {}, agnostic=True, backend='httpx2')
    ) as client:
        response = client.get(endpoint, params={'k': 'a/b'}, headers={'X-Test': 'fixture'})
        assert response.status_code == 200
        headers = {name.lower(): value for name, value in response.json().items()}
        assert headers['x-test'] == 'fixture'
        assert 'authorization' not in headers
        assert client.get(endpoint).status_code == 200

    fallback.assert_called_once()
    assert fallback.call_args.args[1].path_url == '/?k=a%2Fb'
    assert native.call_count == 2


@pytest.mark.parametrize(
    ('method', 'url', 'overrides', 'options'),
    [
        ('post', 'http://127.0.0.1:1', {}, {}),
        ('get', 'http://127.0.0.1:1', {}, {'data': b'body'}),
        ('get', 'http://127.0.0.1:1', {}, {'json': {'body': True}}),
        ('get', 'http://127.0.0.1:1', {}, {'stream': True}),
        ('get', 'http://127.0.0.1:1', {}, {'persist': True}),
        ('get', 'http://127.0.0.1:1/%7e', {}, {}),
        ('get', 'http://127.0.0.1:1', {}, {'headers': {'Authorization': 'Bearer fixture'}}),
        ('get', 'http://127.0.0.1:1', {}, {'cookies': {'session': 'fixture'}}),
        ('get', 'http://127.0.0.1:1', {'allow_redirects': True}, {}),
        ('get', 'https://127.0.0.1:1', {}, {}),
        ('get', 'http://127.0.0.1:1', {'skip_proxy': False, 'proxy': {'http': 'http://127.0.0.1:2'}}, {}),
    ],
    ids=[
        'mutation',
        'body',
        'json',
        'stream',
        'persistent',
        'target-changes',
        'auth',
        'cookies',
        'redirect',
        'tls',
        'proxy',
    ],
)
def test_tcp_refusal_does_not_replay_unproven_requests(
    method: str, url: str, overrides: dict, options: dict, mocker: MockerFixture
):
    mocker.patch.object(socket, 'create_connection', side_effect=ConnectionRefusedError(errno.ECONNREFUSED, 'fixture'))
    fallback = mocker.patch.object(requests.adapters.HTTPAdapter, 'send')
    instance = {'skip_proxy': True, 'allow_redirects': False, **overrides}
    with closing(create_http_client(instance, {}, agnostic=True, backend='httpx2')) as client:
        with pytest.raises(HTTPClientConnectionError):
            getattr(client, method)(url, **options)
    fallback.assert_not_called()


def test_connect_error_without_a_corresponding_tcp_trace_is_not_replayed(mocker: MockerFixture):
    mocker.patch.object(httpx2.HTTPTransport, 'handle_request', side_effect=httpx2.ConnectError('phase unknown'))
    fallback = mocker.patch.object(requests.adapters.HTTPAdapter, 'send')
    with closing(
        create_http_client({'skip_proxy': True, 'allow_redirects': False}, {}, agnostic=True, backend='httpx2')
    ) as client:
        with pytest.raises(HTTPClientConnectionError):
            client.head('http://127.0.0.1:1')
    fallback.assert_not_called()


def test_fallback_failure_preserves_both_failure_categories(mocker: MockerFixture):
    mocker.patch.object(socket, 'create_connection', side_effect=ConnectionRefusedError(errno.ECONNREFUSED, 'fixture'))
    fallback = mocker.patch.object(
        requests.adapters.HTTPAdapter, 'send', side_effect=requests.ConnectionError('fixture')
    )
    with closing(
        create_http_client({'skip_proxy': True, 'allow_redirects': False}, {}, agnostic=True, backend='httpx2')
    ) as client:
        with pytest.raises(HTTPClientConnectionError) as exc:
            client.head('http://127.0.0.1:1')
    fallback.assert_called_once()
    assert exc.value.__notes__ == [
        'httpx2 failed before sending: TCP connection refused; Requests fallback also failed.'
    ]
