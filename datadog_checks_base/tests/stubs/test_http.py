# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import ssl
from datetime import timedelta

import pytest

from datadog_checks.base.stubs.http import FakeHTTPClient, FakeHTTPResponse, RecordedClient, RecordedRequest
from datadog_checks.base.utils.http_exceptions import (
    HTTPClientPeerCertUnavailableError,
    HTTPClientStatusError,
    HTTPClientTimeoutError,
)
from datadog_checks.base.utils.tls import TlsConfig, create_ssl_context


def test_fake_response_returns_only_configured_results():
    json_result = {'items': []}
    response = FakeHTTPResponse(
        status_code=202,
        content=b'complete body',
        text='configured text',
        headers={'X-Test': 'value'},
        json_result=json_result,
        content_chunks=(b'complete ', b'body'),
        lines=('first', 'second'),
        encoding='utf-8',
        elapsed=timedelta(seconds=2),
        cookies={'session': 'abc'},
        links={'next': {'url': 'https://example.test/items?page=2'}},
        url='https://example.test/items',
        reason='Accepted',
        peer_cert=b'certificate',
    )

    assert response.text == 'configured text'
    assert response.json(parse_float=str) == json_result
    assert list(response.iter_content(chunk_size=1, decode_unicode=True)) == [b'complete ', b'body']
    assert list(response.iter_lines(chunk_size=1, decode_unicode=True)) == ['first', 'second']
    assert list(response) == [b'complete ', b'body']
    assert response.get_peer_cert(binary_form=True, raise_if_unavailable=True) == b'certificate'
    assert response.headers['x-test'] == 'value'


def test_fake_response_distinguishes_unavailable_lookup_from_no_peer_certificate():
    unavailable = FakeHTTPResponse()

    assert unavailable.get_peer_cert() is None
    with pytest.raises(HTTPClientPeerCertUnavailableError) as exc_info:
        unavailable.get_peer_cert(raise_if_unavailable=True)

    assert exc_info.value.response is unavailable
    assert FakeHTTPResponse(peer_cert=None).get_peer_cert(raise_if_unavailable=True) is None


def test_fake_response_cannot_query_peer_certificate_after_close():
    response = FakeHTTPResponse(peer_cert=b'certificate')
    response.close()

    with pytest.raises(HTTPClientPeerCertUnavailableError) as exc_info:
        response.get_peer_cert(raise_if_unavailable=True)

    assert exc_info.value.response is response
    assert response.get_peer_cert() is None


@pytest.mark.parametrize(
    ('content', 'encoding', 'expected_text'),
    [
        (b'first line\nsecond line', None, 'first line\nsecond line'),
        (b'caf\xe9', 'latin-1', 'café'),
        (b'\xff\xfebinary', None, '\ufffd\ufffdbinary'),
    ],
)
def test_fake_response_derives_text_and_stream_results_from_content(
    content: bytes, encoding: str | None, expected_text: str
):
    response = FakeHTTPResponse(content=content, encoding=encoding)

    assert response.text == expected_text
    assert list(response.iter_content()) == [content]


@pytest.mark.parametrize(
    ('content', 'encoding', 'decode_unicode', 'expected_lines'),
    [
        pytest.param(b'caf\xe9\nsecond', 'latin-1', True, ['caf\xe9', 'second'], id='decoded with the encoding'),
        pytest.param(b'caf\xe9\nsecond', 'utf-8', True, ['caf\ufffd', 'second'], id='invalid bytes replaced'),
        pytest.param(b'caf\xe9\nsecond', 'latin-1', False, [b'caf\xe9', b'second'], id='bytes unless decoding'),
        pytest.param(b'first\nsecond', None, True, [b'first', b'second'], id='bytes without an encoding'),
    ],
)
def test_fake_response_derives_lines_from_content(
    content: bytes, encoding: str | None, decode_unicode: bool, expected_lines: list[bytes | str]
):
    response = FakeHTTPResponse(content=content, encoding=encoding)

    assert list(response.iter_lines(decode_unicode=decode_unicode)) == expected_lines


def test_fake_response_decodes_lines_with_an_encoding_set_after_creation():
    response = FakeHTTPResponse(content=b'first\nsecond')
    response.encoding = 'utf-8'

    assert list(response.iter_lines(decode_unicode=True)) == ['first', 'second']


def test_fake_response_preserves_explicit_text_and_stream_results():
    response = FakeHTTPResponse(content=b'body', text='', content_chunks=(), lines=())

    assert response.text == ''
    assert list(response.iter_content()) == []
    assert list(response.iter_lines()) == []


def test_fake_response_does_not_derive_metadata_or_json_from_content_or_headers():
    response = FakeHTTPResponse(
        content=b'{"items": []}\nsecond line',
        headers={
            'Content-Type': 'application/json; charset=utf-8',
            'Link': '<https://example.test/items?page=2>; rel=next',
        },
    )

    assert response.encoding is None
    assert response.links == {}
    with pytest.raises(AssertionError, match='No JSON result'):
        response.json()


def test_fake_response_raises_configured_json_error():
    error = ValueError('invalid JSON')
    response = FakeHTTPResponse(json_error=error)

    with pytest.raises(ValueError) as exc_info:
        response.json()

    assert exc_info.value is error


def test_fake_response_json_changes_do_not_reach_later_calls_or_the_configured_result():
    # A real client parses a new object on every call, so a check that edits the result in place affects nothing else.
    payload = {'items': [{'name': 'a', 'secret': 'x'}]}
    response = FakeHTTPResponse(json_result=payload)

    edited = response.json()
    del edited['items'][0]['secret']

    assert edited == {'items': [{'name': 'a'}]}
    assert response.json() == {'items': [{'name': 'a', 'secret': 'x'}]}
    assert payload == {'items': [{'name': 'a', 'secret': 'x'}]}


def test_fake_response_raises_configured_status_error():
    error = HTTPClientStatusError('503 Service Unavailable')
    response = FakeHTTPResponse(status_code=503, status_error=error)

    with pytest.raises(HTTPClientStatusError) as exc_info:
        response.raise_for_status()

    assert exc_info.value is error
    assert error.response is response


@pytest.mark.parametrize(
    ('status_code', 'expected_message'),
    [
        (404, '404 Client Error'),
        (500, '500 Server Error'),
    ],
)
def test_fake_response_derives_status_error_from_status_code(status_code: int, expected_message: str):
    response = FakeHTTPResponse(status_code=status_code)

    with pytest.raises(HTTPClientStatusError, match=expected_message) as exc_info:
        response.raise_for_status()

    assert exc_info.value.response is response


@pytest.mark.parametrize(
    ('iter_method', 'response_options', 'first_result'),
    [
        pytest.param('iter_content', {'content_chunks': (b'first',)}, b'first', id='content'),
        pytest.param('iter_lines', {'lines': ('first',)}, 'first', id='lines'),
    ],
)
def test_fake_response_raises_configured_stream_error_after_results(iter_method, response_options, first_result):
    error = HTTPClientTimeoutError('timed out')
    response = FakeHTTPResponse(stream_error=error, **response_options)
    stream = getattr(response, iter_method)()

    assert next(stream) == first_result
    with pytest.raises(HTTPClientTimeoutError) as exc_info:
        next(stream)

    assert exc_info.value is error


@pytest.mark.parametrize('tls_verify', [False, None])
def test_fake_client_tls_overrides_preserve_defaults(tls_verify: bool | None):
    client = FakeHTTPClient(tls_config={'tls_verify': tls_verify})

    assert client.tls_config['tls_verify'] is tls_verify
    assert client.tls_config['tls_ciphers'] == TlsConfig().tls_ciphers


@pytest.mark.parametrize('tls_verify', [False, None])
def test_fake_client_tls_overrides_disable_ssl_verification(tls_verify: bool | None):
    client = FakeHTTPClient(tls_config={'tls_verify': tls_verify})

    context = create_ssl_context(client.tls_config)
    assert context.verify_mode == ssl.CERT_NONE
    assert context.check_hostname is False


def test_fake_client_tls_overrides_are_isolated():
    overrides = {'tls_ciphers': ['AES128-SHA']}
    first = FakeHTTPClient(tls_config=overrides)
    second = FakeHTTPClient(tls_config=overrides)

    first.tls_config['tls_ciphers'].append('AES256-SHA')

    assert second.tls_config['tls_ciphers'] == ['AES128-SHA']
    assert overrides['tls_ciphers'] == ['AES128-SHA']


def test_created_client_uses_canonical_tls_defaults():
    parent = FakeHTTPClient(tls_config={'tls_ciphers': 'ECDHE+AESGCM'})
    child = parent.create_client()

    assert child.tls_config == TlsConfig().__dict__


def test_created_client_ssl_context_enables_verification():
    parent = FakeHTTPClient(tls_config={'tls_verify': False})
    child = parent.create_client()

    context = create_ssl_context(child.tls_config)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_created_client_tls_settings_are_isolated_from_parent():
    parent = FakeHTTPClient()
    child = parent.create_client()

    child.tls_config['tls_verify'] = False

    assert parent.tls_config['tls_verify'] is True


def test_created_clients_record_their_configuration_in_the_parent():
    parent = FakeHTTPClient()
    child = parent.create_client(instance={'url': 'https://first.test'})

    child.create_client(
        instance={'url': 'https://second.test'},
        init_config={'timeout': 5},
        remapper={'ssl_verify': {'name': 'tls_verify'}},
    )

    assert parent.created_clients == [
        RecordedClient(instance={'url': 'https://first.test'}),
        RecordedClient(
            instance={'url': 'https://second.test'},
            init_config={'timeout': 5},
            remapper={'ssl_verify': {'name': 'tls_verify'}},
        ),
    ]


def test_created_client_records_the_configuration_it_received():
    parent = FakeHTTPClient()
    instance = {'headers': {'X-Token': 'first'}}
    parent.create_client(instance=instance)

    instance['headers']['X-Token'] = 'second'

    assert parent.created_clients == [RecordedClient(instance={'headers': {'X-Token': 'first'}})]


def test_fake_client_matches_responses_and_records_requests():
    client = FakeHTTPClient()
    page_one = FakeHTTPResponse(status_code=202)
    page_two = FakeHTTPResponse(status_code=204)
    url = 'https://example.test/items'
    client.register_response('GET', url, page_two, match_options={'params': {'page': 2}})
    client.register_response('GET', url, page_one, match_options={'params': {'page': 1}})

    assert client.get(url, params={'page': 1}) is page_one
    assert client.get(url, params={'page': 2}) is page_two
    assert client.requests == [
        RecordedRequest(method='GET', url=url, options={'params': {'page': 1}}),
        RecordedRequest(method='GET', url=url, options={'params': {'page': 2}}),
    ]


def test_fake_client_serves_a_registration_for_every_matching_request():
    client = FakeHTTPClient()
    response = FakeHTTPResponse()
    url = 'https://example.test/items'
    client.register_response('GET', url, response)

    assert [client.get(url) for _ in range(3)] == [response, response, response]


def test_fake_client_serves_the_latest_matching_registration():
    client = FakeHTTPClient()
    default = FakeHTTPResponse(status_code=200)
    override = FakeHTTPResponse(status_code=503)
    url = 'https://example.test/items'
    client.register_response('GET', url, default)
    client.register_response('GET', url, override)

    assert [client.get(url) for _ in range(2)] == [override, override]


def test_fake_client_serves_one_time_registrations_in_order_before_repeating_ones():
    client = FakeHTTPClient()
    repeating = FakeHTTPResponse(status_code=200)
    first = FakeHTTPResponse(status_code=503)
    second = FakeHTTPResponse(status_code=504)
    url = 'https://example.test/items'
    client.register_response('GET', url, repeating)
    client.register_response('GET', url, first, once=True)
    client.register_response('GET', url, second, once=True)

    assert [client.get(url) for _ in range(4)] == [first, second, repeating, repeating]
    client.assert_all_responses_consumed()


def test_fake_client_raises_registered_exception():
    client = FakeHTTPClient()
    error = HTTPClientTimeoutError('timed out')
    client.register_response('GET', 'https://example.test/items', error)

    with pytest.raises(HTTPClientTimeoutError) as exc_info:
        client.get('https://example.test/items')

    assert exc_info.value is error


def test_fake_client_reads_configured_cookies():
    client = FakeHTTPClient(cookies={'session': 'abc'})

    assert client.cookies.get('session') == 'abc'


@pytest.mark.parametrize(
    ('persist_connections', 'request_options', 'expected'),
    [
        pytest.param(True, {}, 'fresh', id='client-persists'),
        pytest.param(False, {'persist': True}, 'fresh', id='request-persists'),
        pytest.param(True, {'persist': False}, None, id='request-opts-out'),
    ],
)
def test_fake_client_keeps_response_cookies_only_from_persistent_requests(
    persist_connections: bool, request_options: dict, expected: str | None
):
    client = FakeHTTPClient()
    client.persist_connections = persist_connections
    url = 'https://controller.example/login'
    client.register_response('POST', url, FakeHTTPResponse(cookies={'csrftoken': 'fresh'}))

    client.post(url, **request_options)

    assert client.cookies.get('csrftoken', domain='controller.example') == expected


@pytest.mark.parametrize(
    'bypass',
    [
        pytest.param(True, id='flag'),
        pytest.param(lambda url: url.startswith('https://internal.'), id='callable'),
    ],
)
def test_created_clients_follow_the_parent_proxy_bypass(bypass):
    parent = FakeHTTPClient()
    child = parent.create_client()

    parent.set_should_bypass_proxy(bypass)

    assert child.should_bypass_proxy('https://internal.example/') is True


def test_fake_client_reports_unmatched_request_and_unconsumed_one_time_responses():
    client = FakeHTTPClient()
    url = 'https://example.test/items'
    client.register_response('POST', url, FakeHTTPResponse(), once=True)
    client.register_response('PUT', url, FakeHTTPResponse())

    with pytest.raises(AssertionError, match=r'No registered response matched GET https://example\.test/items'):
        client.get(url)

    with pytest.raises(AssertionError, match='1 registered response was not consumed'):
        client.assert_all_responses_consumed()


def test_fake_client_request_assertions():
    client = FakeHTTPClient()
    url = 'https://example.test/items'
    client.register_response('PUT', url, FakeHTTPResponse())
    client.put(url, json={'name': 'widget'})
    expected = RecordedRequest(method='PUT', url=url, options={'json': {'name': 'widget'}})

    client.assert_requests([expected])
    client.assert_has_request(expected)

    with pytest.raises(AssertionError, match='Expected recorded requests'):
        client.assert_requests([])

    with pytest.raises(AssertionError, match='No recorded request matched'):
        client.assert_has_request(RecordedRequest(method='GET', url=url))


def test_fake_client_records_each_request_when_the_caller_reuses_one_options_container():
    client = FakeHTTPClient()
    url = 'https://example.test/items'
    client.register_response('GET', url, FakeHTTPResponse())

    params = {'take': 30}
    for page in range(3):
        params['skip'] = page * 30
        client.get(url, params=params)

    client.assert_requests(
        [
            RecordedRequest('GET', url, {'params': {'take': 30, 'skip': 0}}),
            RecordedRequest('GET', url, {'params': {'take': 30, 'skip': 30}}),
            RecordedRequest('GET', url, {'params': {'take': 30, 'skip': 60}}),
        ]
    )


def test_fake_client_matches_registrations_made_before_a_match_option_changed():
    client = FakeHTTPClient()
    url = 'https://example.test/items'
    first = FakeHTTPResponse(status_code=201)
    second = FakeHTTPResponse(status_code=202)
    match_options = {'params': {'page': 1}}
    client.register_response('GET', url, first, match_options=match_options)
    match_options['params']['page'] = 2
    client.register_response('GET', url, second, match_options=match_options)

    assert client.get(url, params={'page': 1}) is first
    assert client.get(url, params={'page': 2}) is second


def test_fake_client_accepts_protocol_mapping_request_options():
    client = FakeHTTPClient()
    url = 'https://example.test/items'
    response = FakeHTTPResponse()
    headers = FakeHTTPResponse(headers={'X-Test': 'value'}).headers
    client.register_response('GET', url, response)

    assert client.get(url, headers=headers) is response
    client.assert_requests([RecordedRequest('GET', url, {'headers': {'X-Test': 'value'}})])


def test_fake_client_records_a_body_that_cannot_be_copied():
    client = FakeHTTPClient()
    url = 'https://example.test/upload'
    client.register_response('POST', url, FakeHTTPResponse())
    body = (chunk for chunk in (b'first', b'second'))

    client.post(url, data=body)

    assert client.requests[0].options['data'] is body


class TestFakeHttpLegacyOptions:
    def test_header_views_share_storage(self):
        http = FakeHTTPClient()
        http.options['headers']['X-Token'] = 'abc'
        assert http.get_header('x-token') == 'abc'

        http.set_header('X-Other', 'def')
        assert http.options['headers']['X-Other'] == 'def'
