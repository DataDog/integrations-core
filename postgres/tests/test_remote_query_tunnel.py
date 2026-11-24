# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

"""Postgres remote queries over the Agent's Magic Tunnel wire.

The same candidate checkout serves Postgres and ClickHouse to one Agent, so the Postgres check
answers the tunnel's `remote_query(request_json)` call with the same strict `resolve`/`execute`
wire, no crawl ID, and exact final answer, on top of its unchanged Private Action Runner path.
"""

import json

import pytest

from datadog_checks.base.utils.remote_queries import tracing as rq_tracing
from datadog_checks.postgres import PostgreSql, remote_query

from .remote_query_fakes import FakePool, FakeUploadClient, patch_upload_credentials, valid_request

TASK_ID = '603f58a7-04cf-4ffe-860b-3885457f885c'
UPLOAD_ID = '7c4e2b1a-9f3d-4c8e-b6a5-1d2f3e4a5b6c'
BASE_URL = 'https://api.datad0g.com/api/unstable/its-agent-intake'


@pytest.fixture(autouse=True)
def null_native_producer_tracing(monkeypatch):
    monkeypatch.setattr(
        rq_tracing,
        'open_remote_query_producer_tracing',
        lambda trace_context, integration: rq_tracing.NULL_PRODUCER_TRACING,
    )


@pytest.fixture
def check():
    check = PostgreSql('postgres', {}, [{'host': 'localhost', 'dbname': 'datadog_test', 'username': 'datadog'}])
    check.db_pool = FakePool(rows=[(1,)])
    return check


def tunnel_execute(**extra):
    request = {
        'operation': 'execute',
        'target': {'host': 'localhost', 'port': 5432, 'dbname': 'datadog_test'},
        'query': 'SELECT 1 AS value',
        'includeSchema': False,
        'resultDelivery': {
            'taskId': TASK_ID,
            'uploadId': UPLOAD_ID,
            'baseUrl': BASE_URL,
            'limits': {
                'maxFileBytes': 16777216,
                'maxResultBytes': 107374182400,
                'maxRowBytes': 16777216,
                'maxColumns': 1024,
                'maxSchemaBytes': 1048576,
                'maxPages': 1280,
                'timeoutMs': 30000,
            },
        },
    }
    request.update(extra)
    return request


def test_execute_without_a_crawl_id_uploads_and_answers_succeeded(monkeypatch, check):
    patch_upload_credentials(monkeypatch)
    client = FakeUploadClient()
    monkeypatch.setattr(remote_query.rq_upload, 'RequestsUploadClient', lambda **kwargs: client)

    answer = check.remote_query(json.dumps(tunnel_execute()))

    assert answer == '{"status":"SUCCEEDED"}'
    assert check.db_pool.requested_dbnames == ['datadog_test']
    assert client.run_finalize_calls == 1
    assert client.abort_calls == 0
    assert json.loads(client.descriptor_bodies[0])['format_version'] == 'postgres-copy-csv-v1'


def test_resolve_answers_matched_and_not_found(check):
    matched = {'operation': 'resolve', 'target': {'host': 'LOCALHOST.', 'port': 5432, 'dbname': 'datadog_test'}}
    other = {'operation': 'resolve', 'target': {'host': 'localhost', 'port': 5432, 'dbname': 'other'}}

    assert check.remote_query(json.dumps(matched)) == '{"status":"MATCHED"}'
    answer = json.loads(check.remote_query(json.dumps(other)))
    assert answer['error']['code'] == 'target_not_found'
    assert set(answer) == {'status', 'error'}


def test_failure_aborts_the_session_and_answers_code_and_message_only(monkeypatch, check):
    patch_upload_credentials(monkeypatch)
    client = FakeUploadClient()
    monkeypatch.setattr(remote_query.rq_upload, 'RequestsUploadClient', lambda **kwargs: client)
    request = tunnel_execute()
    request['target']['dbname'] = 'other'

    answer = json.loads(check.remote_query(json.dumps(request)))

    assert answer['status'] == 'FAILED'
    assert answer['error']['code'] == 'target_not_found'
    assert set(answer['error']) == {'code', 'message'}
    assert client.abort_calls == 1
    assert check.db_pool.requested_dbnames == []


@pytest.mark.parametrize(
    'request_json',
    [
        {**tunnel_execute(), 'operation': 'produce_json_pages'},
        {**tunnel_execute(), 'extra': 1},
        {k: v for k, v in tunnel_execute().items() if k != 'includeSchema'},
    ],
)
def test_invalid_tunnel_requests_never_reach_the_database(check, request_json):
    answer = json.loads(check.remote_query(json.dumps(request_json)))

    assert answer['error']['code'] == 'invalid_request'
    assert check.db_pool.requested_dbnames == []


def test_ap_request_still_requires_the_run_id(monkeypatch, check):
    patch_upload_credentials(monkeypatch)
    request = valid_request()
    del request['resultDelivery']['runId']
    events = []

    check.run_remote_query(json.dumps(request), lambda *event: events.append(event))

    assert json.loads(events[-1][1])['error']['code'] == 'invalid_request'
    assert check.db_pool.requested_dbnames == []
