# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

"""ClickHouse remote queries over the Agent's Magic Tunnel wire.

The Agent's tunnel path calls `remote_query(request_json)` on the loaded check with the exact
bridge shape pinned by the Agent's `TestTunnelExecuteBridgeShape`: operation `execute`, the real
task ID, the upload ID, the Agent-chosen intake base URL, the worker limits, and no crawl ID.
These tests drive that wire through the real check and the real upload client; only the
database stream and the intake socket are faked.
"""

import gzip
import json
from types import SimpleNamespace

import pytest
import requests

from datadog_checks.base.utils.remote_queries import tracing as rq_tracing
from datadog_checks.clickhouse import ClickhouseCheck

from .remote_query_fakes import csv_record, make_client, valid_request

# The synthetic harness fixture.
FIXTURE_PORT = 48123
FIXTURE_DB = 'datadog_test_mt_h'
FIXTURE_QUERY = 'SELECT currentDatabase() AS current_db'
FIXTURE_AGENT_HOSTNAME = 'rq-mt-agent-h'

TASK_ID = '603f58a7-04cf-4ffe-860b-3885457f885c'
UPLOAD_ID = '7c4e2b1a-9f3d-4c8e-b6a5-1d2f3e4a5b6c'
BASE_URL = 'https://api.datad0g.com/api/unstable/its-agent-intake'
INTAKE_PREFIX = '{}/uploads/{}'.format(BASE_URL, UPLOAD_ID)


@pytest.fixture(autouse=True)
def null_native_producer_tracing(monkeypatch):
    monkeypatch.setattr(
        rq_tracing,
        'open_remote_query_producer_tracing',
        lambda trace_context, integration: rq_tracing.NULL_PRODUCER_TRACING,
    )


@pytest.fixture
def agent_config(monkeypatch):
    from datadog_checks.base.utils.remote_queries import upload as rq_upload

    def get_config(key):
        return {'api_key': 'TEST_API_KEY', 'site': 'datad0g.com'}.get(key)

    monkeypatch.setattr(rq_upload.datadog_agent, 'get_config', get_config)


@pytest.fixture
def check():
    check = ClickhouseCheck('clickhouse', {}, [{'server': 'localhost', 'port': FIXTURE_PORT, 'db': FIXTURE_DB}])
    check.hostname = FIXTURE_AGENT_HOSTNAME
    return check


@pytest.fixture
def intake(monkeypatch):
    """The intake socket: records every request the real upload client sends."""
    calls = []

    def session_request(session, method, url, headers, data, timeout, allow_redirects):
        assert allow_redirects is False
        body = data.read() if hasattr(data, 'read') else data
        calls.append(SimpleNamespace(method=method, url=url, headers=dict(headers), body=body))
        return SimpleNamespace(status_code=204, content=b'')

    monkeypatch.setattr(requests.Session, 'request', session_request)
    return calls


def tunnel_limits(**extra):
    limits = {
        'maxFileBytes': 16777216,
        'maxResultBytes': 107374182400,
        'maxRowBytes': 16777216,
        'maxColumns': 1024,
        'maxSchemaBytes': 1048576,
        'maxPages': 1280,
        'timeoutMs': 30000,
    }
    limits.update(extra)
    return limits


def tunnel_execute(include_schema=False, **extra):
    request = {
        'operation': 'execute',
        'target': {'host': 'localhost', 'port': FIXTURE_PORT, 'dbname': FIXTURE_DB},
        'query': FIXTURE_QUERY,
        'includeSchema': include_schema,
        'resultDelivery': {'taskId': TASK_ID, 'uploadId': UPLOAD_ID, 'baseUrl': BASE_URL, 'limits': tunnel_limits()},
    }
    request.update(extra)
    return request


def fixture_database_client():
    return make_client(names=('current_db',), types=('String',), rows=[[FIXTURE_DB]])


def answer_of(check, request):
    return check.remote_query(json.dumps(request))


def test_the_check_exposes_the_agent_capability_gate(check):
    assert callable(check.remote_query)


def test_execute_uploads_the_fixture_result_through_the_intake_session(monkeypatch, agent_config, check, intake):
    database_client = fixture_database_client()
    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: database_client)

    answer = answer_of(check, tunnel_execute(include_schema=True))

    # Exactly the final outcome the Agent accepts.
    assert answer == '{"status":"SUCCEEDED"}'
    # The query reached the database verbatim, exactly once.
    assert [call['query'] for call in database_client.raw_stream_calls] == [FIXTURE_QUERY]
    # The session is the upload ID's: descriptor, one page, finalize, in that order, nothing aborted.
    assert [(call.method, call.url) for call in intake] == [
        ('POST', INTAKE_PREFIX + '/descriptor'),
        ('PUT', INTAKE_PREFIX + '/pages/0'),
        ('POST', INTAKE_PREFIX + '/finalize'),
    ]
    assert {call.headers['dd-api-key'] for call in intake} == {'TEST_API_KEY'}

    descriptor, page, finalize = intake
    assert json.loads(descriptor.body) == {
        'format_version': 'csv-json-cell-v1',
        'include_schema': True,
        'agent_hostname': FIXTURE_AGENT_HOSTNAME,
        'columns': [{'column_name': 'current_db', 'vendor_data_type': 'String', 'logical_type': 'string'}],
    }
    # The page is the CSV source record of one canonical JSON cell (a CSV-quoted JSON string token),
    # with intake's page headers.
    source = page.body if 'Content-Encoding' not in page.headers else gzip.decompress(page.body)
    assert source == csv_record([json.dumps(FIXTURE_DB).encode()])
    assert page.headers['X-DD-Source-Page-Rows'] == '1'
    assert page.headers['X-DD-Record-Offset'] == '0'
    assert page.headers['X-DD-Source-Page-Bytes'] == str(len(source))
    assert json.loads(finalize.body) == {'expected_page_count': 1}


def test_the_upload_envelope_carries_no_crawl_id(monkeypatch, agent_config, check, intake):
    # The tunnel has no crawl: no request may carry the upload ID, or anything else, in its place.
    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: fixture_database_client())

    answer_of(check, tunnel_execute())

    descriptor = json.loads(intake[0].body)
    assert set(descriptor) == {'format_version', 'include_schema', 'agent_hostname', 'columns'}
    assert not any(b'crawl' in call.body for call in intake if call.method == 'POST')


def test_the_page_budget_assumes_the_longest_crawl_id_intake_accepts(monkeypatch, agent_config, check, intake):
    # Intake stamps its session's crawl ID into each final page, so the producer sizes against the
    # longest one it admits. A file budget that fits the envelope only with a shorter crawl ID
    # fails closed rather than producing a page intake would refuse.
    from datadog_checks.base.utils.remote_queries import pages as rq_pages

    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: fixture_database_client())
    envelope = len(
        rq_pages.page_prefix(
            run_id='x' * 128, task_id=TASK_ID, record_offset=0, agent_hostname=FIXTURE_AGENT_HOSTNAME, schema_json=None
        )
    ) + len(rq_pages.PAGE_SUFFIX)
    request = tunnel_execute()
    request['resultDelivery']['limits'] = tunnel_limits(
        maxFileBytes=envelope - 1, maxRowBytes=envelope - 1, maxSchemaBytes=envelope - 1, maxResultBytes=envelope - 1
    )

    answer = json.loads(answer_of(check, request))

    assert answer['status'] == 'FAILED'
    assert answer['error']['code'] == 'max_file_bytes_exceeded'


def test_the_sizing_placeholder_never_reaches_uploads_or_logs(monkeypatch, caplog, agent_config, check, intake):
    # The placeholder only sizes pages: it must not appear in any upload URL, header or body, nor in
    # any log line, and the log must not present the upload ID as a crawl ID.
    from datadog_checks.base.utils.remote_queries import contract as rq_contract

    placeholder = rq_contract.REMOTE_QUERY_ABSENT_CRAWL_ID_SIZING_PLACEHOLDER
    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: fixture_database_client())
    caplog.set_level('DEBUG')

    assert answer_of(check, tunnel_execute(include_schema=True)) == '{"status":"SUCCEEDED"}'

    for call in intake:
        sent = call.body if 'Content-Encoding' not in call.headers else gzip.decompress(call.body)
        assert placeholder.encode() not in sent
        assert placeholder not in call.url
        assert placeholder not in str(call.headers)
    assert placeholder not in caplog.text
    page_logs = [record.getMessage() for record in caplog.records if 'page_uploaded' in record.getMessage()]
    assert page_logs
    assert all('crawl_id' not in line and 'upload_id=' + UPLOAD_ID in line for line in page_logs)


def test_agent_trace_context_is_injected_on_the_upload_requests(monkeypatch, agent_config, check, intake):
    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: fixture_database_client())
    request = tunnel_execute(traceContext={'traceId': '123', 'parentId': '456', 'samplingPriority': 1})

    assert answer_of(check, request) == '{"status":"SUCCEEDED"}'

    assert {call.headers['x-datadog-trace-id'] for call in intake} == {'123'}


def test_resolve_matches_the_fixture_target(check):
    request = {'operation': 'resolve', 'target': {'host': 'LOCALHOST.', 'port': FIXTURE_PORT, 'dbname': FIXTURE_DB}}

    assert answer_of(check, request) == '{"status":"MATCHED"}'


def test_resolve_of_a_different_database_is_target_not_found(check):
    request = {'operation': 'resolve', 'target': {'host': 'localhost', 'port': FIXTURE_PORT, 'dbname': 'other'}}

    answer = json.loads(answer_of(check, request))

    assert answer['status'] == 'FAILED'
    assert answer['error']['code'] == 'target_not_found'
    assert set(answer['error']) == {'code', 'message'}


@pytest.mark.parametrize(
    'request_json',
    [
        {
            'operation': 'resolve',
            'target': {'host': 'localhost', 'port': FIXTURE_PORT, 'dbname': FIXTURE_DB},
            'query': 'x',
        },
        {'operation': 'resolve'},
        {'operation': 'resolve', 'target': {'host': 'localhost'}},
    ],
)
def test_resolve_accepts_the_target_only(check, request_json):
    answer = json.loads(answer_of(check, request_json))

    assert answer['status'] == 'FAILED'
    assert answer['error']['code'] == 'invalid_request'


def test_execute_of_an_unmatched_target_never_reaches_the_database_or_intake_but_aborts_the_session(
    monkeypatch, agent_config, check, intake
):
    database_client = fixture_database_client()
    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: database_client)
    request = tunnel_execute()
    request['target']['dbname'] = 'other'

    answer = json.loads(answer_of(check, request))

    assert answer['error']['code'] == 'target_not_found'
    assert database_client.raw_stream_calls == []
    assert [(call.method, call.url) for call in intake] == [('POST', INTAKE_PREFIX + '/abort')]


def test_a_database_failure_is_a_fixed_text_failure_and_aborts_the_session(monkeypatch, agent_config, check, intake):
    from clickhouse_connect.driver.exceptions import DatabaseError

    database_client = make_client(raw_stream_error=DatabaseError('SECRET_DO_NOT_LOG table does not exist'))
    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: database_client)

    answer = answer_of(check, tunnel_execute())

    assert json.loads(answer) == {
        'status': 'FAILED',
        'error': {'code': 'query_failed', 'message': 'Remote query execution failed.'},
    }
    assert 'SECRET_DO_NOT_LOG' not in answer
    assert intake[-1].url == INTAKE_PREFIX + '/abort'


def test_the_site_check_still_guards_the_api_key(monkeypatch, agent_config, check, intake):
    # The Agent chooses the base URL; the integration still refuses one off the Agent's site.
    database_client = fixture_database_client()
    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: database_client)
    request = tunnel_execute()
    request['resultDelivery']['baseUrl'] = 'https://api.datadoghq.com/api/unstable/its-agent-intake'

    answer = json.loads(answer_of(check, request))

    assert answer['error']['code'] == 'invalid_request'
    assert database_client.raw_stream_calls == []
    assert intake == []


def test_a_missing_api_key_fails_before_the_database_or_intake(monkeypatch, check, intake):
    from datadog_checks.base.utils.remote_queries import upload as rq_upload

    monkeypatch.setattr(rq_upload.datadog_agent, 'get_config', lambda key: 'datad0g.com' if key == 'site' else None)
    database_client = fixture_database_client()
    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: database_client)

    answer = json.loads(answer_of(check, tunnel_execute()))

    assert answer['error']['code'] == 'credentials_unavailable'
    assert database_client.raw_stream_calls == []
    assert intake == []


# Private Action Runner regressions: the same check still serves the AP request unchanged.


def test_ap_request_through_run_remote_query_still_uploads(monkeypatch, agent_config, check, intake):
    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: fixture_database_client())
    request = valid_request(query=FIXTURE_QUERY, host='localhost', port=FIXTURE_PORT, dbname=FIXTURE_DB)
    request['resultDelivery']['baseUrl'] = BASE_URL
    request['resultDelivery']['uploadId'] = UPLOAD_ID
    events = []

    check.run_remote_query(json.dumps(request), lambda *event: events.append(event))

    assert json.loads(events[-1][1]) == {'status': 'SUCCEEDED'}
    assert [call.url for call in intake] == [
        INTAKE_PREFIX + '/descriptor',
        INTAKE_PREFIX + '/pages/0',
        INTAKE_PREFIX + '/finalize',
    ]


def test_ap_request_without_a_run_id_is_still_invalid(monkeypatch, agent_config, check, intake):
    database_client = fixture_database_client()
    monkeypatch.setattr(check, 'create_remote_query_client', lambda **kwargs: database_client)
    request = valid_request(query=FIXTURE_QUERY, host='localhost', port=FIXTURE_PORT, dbname=FIXTURE_DB)
    del request['resultDelivery']['runId']
    events = []

    check.run_remote_query(json.dumps(request), lambda *event: events.append(event))

    metadata = json.loads(events[-1][1])
    assert metadata['error']['code'] == 'invalid_request'
    assert 'resultDelivery.runId' in metadata['error']['message']
    assert database_client.raw_stream_calls == []
    assert intake == []


def test_ap_vocabulary_is_not_accepted_on_the_tunnel_entry_point(check):
    answer = json.loads(answer_of(check, {**tunnel_execute(), 'operation': 'produce_json_pages'}))

    assert answer['error']['code'] == 'invalid_request'


def test_tunnel_vocabulary_is_not_accepted_on_the_ap_entry_point(check):
    events = []

    check.run_remote_query(json.dumps(tunnel_execute()), lambda *event: events.append(event))

    assert json.loads(events[-1][1])['error']['code'] == 'invalid_request'
