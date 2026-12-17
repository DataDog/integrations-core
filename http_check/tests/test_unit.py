# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import socket
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from ssl import PEM_cert_to_DER_cert

import mock
import pytest
from cryptography import x509

from datadog_checks.base import AgentCheck
from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse
from datadog_checks.base.utils.http_exceptions import (
    HTTPClientConnectionError,
    HTTPClientConnectTimeoutError,
    HTTPClientInvalidURLError,
    HTTPClientPeerCertUnavailableError,
    HTTPClientReadTimeoutError,
    HTTPClientRequestError,
    HTTPClientSSLError,
    HTTPClientStatusError,
)
from datadog_checks.http_check import HTTPCheck, http_check


def test__init__():
    # empty values should be ignored
    init_config = {'ca_certs': ''}
    # `get_ca_certs_path` needs to be mocked because it's used as fallback when
    # init_config doesn't contain `ca_certs`
    with mock.patch('datadog_checks.http_check.http_check.get_ca_certs_path', return_value='bar'):
        http_check = HTTPCheck('http_check', init_config, [{}])
        assert http_check.ca_certs == 'bar'

    # normal case
    init_config = {'ca_certs': 'foo'}
    http_check = HTTPCheck('http_check', init_config, [{}])
    assert http_check.ca_certs == 'foo'


def test_instances_do_not_share_data():
    http_check_1 = HTTPCheck('http_check', {'ca_certs': 'foo'}, [{}])
    http_check_1.HTTP_CONFIG_REMAPPER['ca_certs']['default'] = 'foo'
    http_check_2 = HTTPCheck('http_check', {'ca_certs': 'bar'}, [{}])
    http_check_2.HTTP_CONFIG_REMAPPER['ca_certs']['default'] = 'bar'

    assert http_check_1.HTTP_CONFIG_REMAPPER['ca_certs']['default'] == 'foo'
    assert http_check_2.HTTP_CONFIG_REMAPPER['ca_certs']['default'] == 'bar'


def test_message_lenght_when_content_is_too_long():
    max_lenght = http_check.MESSAGE_LENGTH
    try:
        http_check.MESSAGE_LENGTH = 25
        too_long_content = 'this message is too long'
        error_message = 'There has been an error.'
        message = HTTPCheck._include_content(True, error_message, too_long_content)
    finally:
        http_check.MESSAGE_LENGTH = max_lenght

    assert len(message) == 25
    assert error_message in message
    assert too_long_content not in message


def test_message_lenght_when_content_is_ok():
    content = '''{
    "HikariPool-1.pool.ConnectivityCheck" : {
        "healthy" : true
    },
    "database" : {
        "healthy" : true,
        "message" : "Service located at jdbc ostgresql://pgbouncer-server.staging.net is alive. Version: 1.5"
    },
    "deadlocks" : {
        "healthy" : true
    }
    "gateway" : {
        "healthy" : true,
        "message" : "Service located at https://apis.staging.eu.people-doc.com is alive."
    }
}'''
    error_message = 'There has been an error.'
    message = HTTPCheck._include_content(True, error_message, content)

    assert len(message) < http_check.MESSAGE_LENGTH
    assert content in message
    assert error_message in message


def test_message_when_content_is_disabled():
    content = "This is not part of the message"
    error_message = 'There has been an error.'
    message = HTTPCheck._include_content(False, error_message, content)

    assert message == error_message
    assert content not in message


URL = 'http://foo.bar'
URL_TAG = 'url:{}'.format(URL)
INSTANCE_TAG = 'instance:http_outcome_tag'


def _make_check(**extra):
    instance = {'name': 'http_outcome_tag', 'url': URL, 'timeout': 1}
    instance.update(extra)
    return HTTPCheck('http_check', {'ca_certs': 'foo'}, [instance]), instance


def test_http_outcome_tag_absent_by_default(
    aggregator: AggregatorStub,
    dd_run_check: Callable[[HTTPCheck], str],
    fake_http_response: Callable[..., FakeHTTPResponse],
):
    """Without `enable_http_outcome_tag`, no metric carries an `http_outcome` tag."""
    check, _ = _make_check()
    fake_http_response(URL, b'hello', elapsed=timedelta(seconds=0.5))

    dd_run_check(check)

    expected_tags = [URL_TAG, INSTANCE_TAG]
    aggregator.assert_metric('network.http.can_connect', value=1.0, tags=expected_tags, count=1)
    aggregator.assert_metric('network.http.cant_connect', value=0.0, tags=expected_tags, count=1)
    aggregator.assert_metric('network.http.response_time', value=0.5, tags=expected_tags, count=1)


@pytest.mark.parametrize(
    'status_code, can_connect, cant_connect',
    [
        pytest.param(200, 1.0, 0.0, id='2xx response'),
        pytest.param(500, 0.0, 1.0, id='non-2xx response'),
    ],
)
def test_http_outcome_tag_added_when_enabled(
    aggregator: AggregatorStub,
    dd_run_check: Callable[[HTTPCheck], str],
    fake_http_response: Callable[..., FakeHTTPResponse],
    status_code: int,
    can_connect: float,
    cant_connect: float,
):
    """All three metrics carry the numeric status code, including for error responses."""
    check, _ = _make_check(enable_http_outcome_tag=True)
    fake_http_response(URL, b'hello', status_code=status_code, elapsed=timedelta(seconds=0.5))

    dd_run_check(check)

    expected_tags = [URL_TAG, INSTANCE_TAG, 'http_outcome:{}'.format(status_code)]
    aggregator.assert_metric('network.http.can_connect', value=can_connect, tags=expected_tags, count=1)
    aggregator.assert_metric('network.http.cant_connect', value=cant_connect, tags=expected_tags, count=1)
    aggregator.assert_metric('network.http.response_time', value=0.5, tags=expected_tags, count=1)


def test_http_outcome_tag_reports_status_code_when_content_match_fails(
    aggregator: AggregatorStub,
    dd_run_check: Callable[[HTTPCheck], str],
    fake_http_response: Callable[..., FakeHTTPResponse],
):
    """`http_outcome` is what HTTP returned, not the verdict: a 200 that fails `content_match` is down."""
    check, _ = _make_check(enable_http_outcome_tag=True, content_match='not in the body')
    fake_http_response(URL, b'hello', elapsed=timedelta(seconds=0.5))

    dd_run_check(check)

    expected_tags = [URL_TAG, INSTANCE_TAG, 'http_outcome:200']
    aggregator.assert_metric('network.http.can_connect', value=0.0, tags=expected_tags, count=1)
    aggregator.assert_metric('network.http.cant_connect', value=1.0, tags=expected_tags, count=1)
    aggregator.assert_metric('network.http.response_time', value=0.5, tags=expected_tags, count=1)
    aggregator.assert_service_check(HTTPCheck.SC_STATUS, status=AgentCheck.CRITICAL, count=1)


@pytest.mark.parametrize(
    'error, expected_outcome, expected_message',
    [
        pytest.param(HTTPClientSSLError('bad cert'), 'ssl_error', 'TLS error: bad cert', id='ssl_error'),
        pytest.param(
            HTTPClientConnectTimeoutError('too slow'), 'timeout', 'Request timed out: too slow', id='connect_timeout'
        ),
        pytest.param(
            HTTPClientReadTimeoutError('too slow'), 'timeout', 'Request timed out: too slow', id='read_timeout'
        ),
        pytest.param(socket.timeout('too slow'), 'timeout', 'Request timed out: too slow', id='socket_timeout'),
        pytest.param(
            HTTPClientConnectionError('refused'), 'connection_error', 'Connection error: refused', id='connection_error'
        ),
        pytest.param(
            OSError('no such file'), 'socket_error', "Socket error: OSError('no such file')", id='socket_error'
        ),
        pytest.param(HTTPClientInvalidURLError('bad url'), 'socket_error', 'Request error: bad url', id='invalid_url'),
        pytest.param(
            HTTPClientRequestError('too many redirects'),
            'socket_error',
            'Request error: too many redirects',
            id='other_request_error',
        ),
        pytest.param(
            HTTPClientStatusError('401 Unauthorized'),
            'socket_error',
            'Request error: 401 Unauthorized',
            id='auth_token_status_error',
        ),
    ],
)
def test_failed_request_reports_outcome_and_message(
    aggregator: AggregatorStub,
    dd_run_check: Callable[[HTTPCheck], str],
    fake_http: FakeHTTPClient,
    error: Exception,
    expected_outcome: str,
    expected_message: str,
):
    """A failed request reports the failure category instead of a status code or a response time."""
    check, _ = _make_check(enable_http_outcome_tag=True)
    fake_http.register_response('GET', URL, error)

    dd_run_check(check)

    expected_tags = [URL_TAG, INSTANCE_TAG, f'http_outcome:{expected_outcome}']
    aggregator.assert_metric('network.http.can_connect', value=0.0, tags=expected_tags, count=1)
    aggregator.assert_metric('network.http.cant_connect', value=1.0, tags=expected_tags, count=1)
    aggregator.assert_metric('network.http.response_time', count=0)
    aggregator.assert_service_check(HTTPCheck.SC_STATUS, status=AgentCheck.CRITICAL, count=1)
    (service_check,) = aggregator.service_checks(HTTPCheck.SC_STATUS)
    assert service_check.message.startswith(f'{expected_message}. Connection failed after ')


@pytest.mark.parametrize('check_expiration', [True, False])
def test_unavailable_response_certificate_lookup_fails_without_probing(
    fake_http: FakeHTTPClient, monkeypatch: pytest.MonkeyPatch, check_expiration: bool
):
    url = 'https://foo.bar'
    check, instance = _make_check(url=url, use_cert_from_response=True, check_certificate_expiration=check_expiration)
    fake_http.register_response('GET', url, FakeHTTPResponse())
    monkeypatch.setattr(check, 'check_cert_expiration', lambda *_: pytest.fail('Unexpected certificate probe'))

    with pytest.raises(HTTPClientPeerCertUnavailableError):
        check.check(instance)


@pytest.mark.parametrize(
    ('request_fails', 'expected_http_status'),
    [
        pytest.param(False, AgentCheck.OK, id='no_certificate'),
        pytest.param(True, AgentCheck.CRITICAL, id='failed_request'),
    ],
)
def test_certificate_expiration_falls_back_to_probe(
    aggregator: AggregatorStub,
    dd_run_check: Callable[[HTTPCheck], str],
    fake_http: FakeHTTPClient,
    monkeypatch: pytest.MonkeyPatch,
    request_fails: bool,
    expected_http_status: int,
):
    url = 'https://foo.bar'
    check, _ = _make_check(url=url, use_cert_from_response=True, check_certificate_expiration=True)
    result = HTTPClientConnectionError('connection refused') if request_fails else FakeHTTPResponse(peer_cert=None)
    fake_http.register_response('GET', url, result)
    monkeypatch.setattr(check, 'check_cert_expiration', lambda *_: (AgentCheck.WARNING, 10, 864000, 'Expiring soon'))

    dd_run_check(check)

    aggregator.assert_service_check(HTTPCheck.SC_STATUS, status=expected_http_status, count=1)
    aggregator.assert_service_check(HTTPCheck.SC_SSL_CERT, status=AgentCheck.WARNING, count=1)
    aggregator.assert_metric('http.ssl.days_left', value=10, count=1)
    aggregator.assert_metric('http.ssl.seconds_left', value=864000, count=1)


def test_response_certificate_supplies_expiration(
    aggregator: AggregatorStub,
    dd_run_check: Callable[[HTTPCheck], str],
    fake_http: FakeHTTPClient,
    monkeypatch: pytest.MonkeyPatch,
):
    url = 'https://foo.bar'
    check, _ = _make_check(url=url, use_cert_from_response=True, check_certificate_expiration=True)
    pem = (Path(__file__).parent / 'compose' / 'certs-builder' / 'ca.crt').read_text()
    der = PEM_cert_to_DER_cert(pem)
    expires_at = x509.load_der_x509_certificate(der).not_valid_after_utc
    fake_http.register_response('GET', url, FakeHTTPResponse(peer_cert=der))
    monkeypatch.setattr(check, 'check_cert_expiration', lambda *_: pytest.fail('Unexpected certificate probe'))

    dd_run_check(check)

    seconds_left = (expires_at - datetime.now(timezone.utc)).total_seconds()
    aggregator.assert_metric('http.ssl.seconds_left', value=pytest.approx(seconds_left, abs=2), count=1)
