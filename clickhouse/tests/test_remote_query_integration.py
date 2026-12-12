# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)


import json

import pytest

from datadog_checks.base.utils.remote_queries import upload as rq_upload
from datadog_checks.clickhouse import remote_query
from datadog_checks.clickhouse.remote_query import ClickhouseRemoteQueryHandler

from .remote_query_fakes import (
    BASE_URL,
    RUN_ID,
    TASK_ID,
    UPLOAD_ID,
    FakeUploadClient,
    assembled_pages,
    assert_success,
    valid_limits,
)

UNSUPPORTED_REMOTE_QUERY_VERSIONS = {'18', '19', '20', '21.8'}


def _is_remote_query_supported():
    from .common import CLICKHOUSE_VERSION

    if CLICKHOUSE_VERSION == 'latest':
        return True
    return CLICKHOUSE_VERSION not in UNSUPPORTED_REMOTE_QUERY_VERSIONS


pytestmark_integration = pytest.mark.skipif(
    not _is_remote_query_supported(),
    reason='Remote queries need the JSONCompactEachRowWithNamesAndTypes format (ClickHouse 22.7+)',
)


def real_server_request(instance, query, include_schema=False):
    """A request whose limits admit single-row multi-MiB proof payloads.

    ``maxRowBytes``/``maxFileBytes`` are sized for one 32 MiB payload row plus its envelope,
    and the timeout allows the largest payload to stream through.
    """
    limits = valid_limits(maxRowBytes=40 * 1024 * 1024, maxFileBytes=64 * 1024 * 1024, timeoutMs=30_000)
    request = {
        'operation': 'produce_json_pages',
        'target': {'host': instance['server'], 'port': int(instance['port']), 'dbname': 'default'},
        'query': query,
        'resultDelivery': {
            'runId': RUN_ID,
            'taskId': TASK_ID,
            'uploadId': UPLOAD_ID,
            'baseUrl': BASE_URL,
            'limits': limits,
        },
    }
    if include_schema:
        request['includeSchema'] = True
    return request


def patch_real_check(monkeypatch, instance):
    """Configure Agent credentials and build a real check for the running fixture."""
    from datadog_checks.clickhouse import ClickhouseCheck

    def get_config(key):
        if key == 'api_key':
            return 'TEST_API_KEY'
        if key == 'site':
            return 'datad0g.com'
        return None

    monkeypatch.setattr(rq_upload.datadog_agent, 'get_config', get_config)
    return ClickhouseCheck('clickhouse', {}, [instance])


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytestmark_integration
def test_remote_query_registers_descriptor_and_sends_source_pages_against_real_clickhouse(instance, monkeypatch):
    """End-to-end producer path against a real server: descriptor, CSV source page, final status."""
    check = patch_real_check(monkeypatch, instance)

    request = {
        'operation': 'produce_json_pages',
        'target': {'host': instance['server'], 'port': int(instance['port']), 'dbname': 'default'},
        'query': 'SELECT 1 AS value',
        'includeSchema': True,
        'resultDelivery': {
            'runId': RUN_ID,
            'taskId': TASK_ID,
            'uploadId': UPLOAD_ID,
            'baseUrl': BASE_URL,
            'limits': valid_limits(),
        },
    }
    fake = FakeUploadClient()

    # No client factory is injected: the real check creates the per-run client itself.
    events = list(ClickhouseRemoteQueryHandler(check).execute(request, http_client=fake))

    final = assert_success(events)
    pages = assembled_pages(fake)
    assert list(pages) == [0]
    assert pages[0] == b'1\n'
    # One registration with the stream header's real type string and logical type, before
    # any page is uploaded.
    (descriptor_body,) = fake.descriptor_bodies
    assert json.loads(descriptor_body)['columns'] == [
        {
            'column_name': 'value',
            'vendor_data_type': 'UInt8',
            'logical_type': 'integer',
        }
    ]
    # One complete page uploaded as one direct PUT: exact whole-page identity, rows exact.
    (page_call,) = fake.put_page_calls
    assert page_call.batch_index == 0
    assert page_call.record_offset == 0
    assert page_call.source_bytes == len(pages[0])
    assert page_call.rows == 1
    assert fake.run_finalize_calls == 1
    assert final == {'status': 'SUCCEEDED'}


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytestmark_integration
def test_remote_query_binary_proof_query_preserves_nul_payload_against_real_clickhouse(instance, monkeypatch):
    """The binary proof query's NUL payload survives the real server's JSON stream exactly."""
    check = patch_real_check(monkeypatch, instance)
    fake = FakeUploadClient()

    request = real_server_request(instance, remote_query.REMOTE_QUERY_BINARY_QUERY)
    events = list(ClickhouseRemoteQueryHandler(check).execute(request, http_client=fake))

    assert_success(events)
    (page,) = assembled_pages(fake).values()
    # The payload is the exact three bytes NUL, 'a', 'b': the page carries the server's line
    # with the NUL escaped exactly as the server rendered it.
    assert page == b'["\\u0000ab"]\n'


@pytest.mark.integration
@pytest.mark.usefixtures('dd_environment')
@pytestmark_integration
@pytest.mark.parametrize(
    'query, expected_payload_bytes, include_schema',
    [
        (remote_query.REMOTE_QUERY_SEED_QUERY, None, False),
        (remote_query.REMOTE_QUERY_IDENTITY_QUERY, None, True),
        (remote_query.REMOTE_QUERY_BINARY_QUERY, None, False),
    ]
    + [
        (remote_query._proof_payload_query(size_bytes), size_bytes, False)
        for size_bytes in remote_query.REMOTE_QUERY_PROOF_PAYLOAD_SIZES_BYTES
    ],
    ids=['seed', 'identity-schema', 'binary', '1mib', '2mib', '4mib', '8mib', '16mib', '32mib'],
)
def test_remote_query_proof_queries_execute_against_real_clickhouse(
    instance, monkeypatch, query, expected_payload_bytes, include_schema
):
    """Every proof query executes on a real server and produces one exact row."""
    check = patch_real_check(monkeypatch, instance)
    fake = FakeUploadClient()

    request = real_server_request(instance, query, include_schema=include_schema)
    events = list(ClickhouseRemoteQueryHandler(check).execute(request, http_client=fake))

    assert_success(events)
    pages = assembled_pages(fake)
    # Every proof query is a single row: one page uploaded as one direct PUT, bounded by
    # maxFileBytes, with the exact whole-page identity declared on the request.
    assert list(pages) == [0]
    (page_call,) = fake.put_page_calls
    assert page_call.source_bytes == len(pages[0])
    assert page_call.source_bytes <= 64 * 1024 * 1024
    assert page_call.rows == 1
    assert fake.run_finalize_calls == 1
    # The single row is one forwarded JSON array line.
    (record,) = [json.loads(line) for line in pages[0].splitlines()]
    if expected_payload_bytes is not None:
        # The single payload column carries exactly the intended byte count of 'x' bytes.
        assert record == ['x' * expected_payload_bytes]
    elif query == remote_query.REMOTE_QUERY_IDENTITY_QUERY:
        # The identity query proves the matched server without a fixture: real host, user,
        # and version strings.
        assert len(record) == 3
        assert all(isinstance(value, str) and value for value in record)
    elif query == remote_query.REMOTE_QUERY_BINARY_QUERY:
        # The binary payload is the exact three bytes NUL, 'a', 'b' (the dedicated
        # NUL-payload test pins the escaped line against the page bytes).
        assert record == ['\x00ab']
    else:
        assert record == [1]
