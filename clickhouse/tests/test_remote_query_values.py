# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)


import json

import pytest

from datadog_checks.clickhouse import remote_query

from .remote_query_fakes import (
    FakeClickhouseClient,
    FakeUploadClient,
    assembled_pages,
    assert_failed_event,
    assert_success,
    bounded_request,
    collect_events,
    compact_json_line,
    make_check,
    make_client,
    patch_upload_credentials,
    raw_stream_body,
    valid_request,
)


def test_producer_rejects_duplicate_result_column_names_before_row_data(monkeypatch):
    patch_upload_credentials(monkeypatch)
    clickhouse_client = make_client(names=('value', 'value'), types=('UInt8', 'UInt8'), rows=[[1, 1]])
    fake = FakeUploadClient()

    events = collect_events(valid_request(), make_check(), upload_client=fake, clickhouse_client=clickhouse_client)

    assert_failed_event(events, 'duplicate_columns', 'value')
    assert fake.put_page_calls == []


def test_producer_rejects_duplicate_columns_even_with_schema_disabled(monkeypatch):
    patch_upload_credentials(monkeypatch)
    clickhouse_client = make_client(names=('v', 'v', 'v'), types=('UInt8', 'UInt8', 'UInt8'), rows=[[1, 2, 3]])

    events = collect_events(valid_request(), make_check(), clickhouse_client=clickhouse_client)

    assert_failed_event(events, 'duplicate_columns')


def test_producer_rejects_columns_beyond_max_columns(monkeypatch):
    patch_upload_credentials(monkeypatch)
    clickhouse_client = make_client(names=('a', 'b', 'c'), types=('UInt8', 'UInt8', 'UInt8'), rows=[[1, 2, 3]])
    request = bounded_request(maxColumns=2)

    events = collect_events(request, make_check(), clickhouse_client=clickhouse_client)

    assert_failed_event(events, 'max_columns_exceeded')


def test_producer_forwards_row_lines_without_decoding_values(monkeypatch):
    patch_upload_credentials(monkeypatch)
    # Intake owns value decoding, so the lines ride the page exactly as the server rendered
    # them: quoted and unquoted numbers, escapes, raw UTF-8, null, and booleans, unchanged.
    row_lines = [
        b'["18446744073709551615","12345678901234567890.1234567890",1e-7,-0,null,true]',
        b'["he said \\"hi\\"\\nend","h\xc3\xa9llo",0,"nan",false,0]',
    ]
    clickhouse_client = FakeClickhouseClient(
        raw_stream_body(
            compact_json_line(('a', 'b', 'c', 'd', 'e', 'f')),
            compact_json_line(('UInt64', 'Decimal(38, 10)', 'Float64', 'Int64', 'Nullable(String)', 'Bool')),
            *row_lines,
        )
    )
    fake = FakeUploadClient()

    events = collect_events(valid_request(), make_check(), upload_client=fake, clickhouse_client=clickhouse_client)

    assert_success(events)
    assert assembled_pages(fake) == {0: b'\n'.join(row_lines) + b'\n'}
    assert [(c['vendor_data_type'], c['logical_type']) for c in json.loads(fake.descriptor_bodies[0])['columns']] == [
        ('UInt64', 'integer'),
        ('Decimal(38, 10)', 'decimal'),
        ('Float64', 'float'),
        ('Int64', 'integer'),
        ('Nullable(String)', 'string'),
        ('Bool', 'boolean'),
    ]


@pytest.mark.parametrize(
    'type_string',
    [
        'Array(String)',
        'Map(String, UInt64)',
        'Tuple(UInt8)',
        'JSON',
        'LowCardinality(Array(String))',
    ],
)
def test_producer_rejects_nested_column_types_before_registering_the_descriptor(monkeypatch, type_string):
    patch_upload_credentials(monkeypatch)
    clickhouse_client = make_client(names=('nested',), types=(type_string,), rows=[[None]])
    fake = FakeUploadClient()

    events = collect_events(valid_request(), make_check(), upload_client=fake, clickhouse_client=clickhouse_client)

    assert_failed_event(events, 'unsupported_column', 'toJSONString')
    assert fake.descriptor_bodies == []


def test_first_rows_read_with_the_header_are_framed_with_the_rest_of_the_stream(monkeypatch):
    patch_upload_credentials(monkeypatch)
    # The first read carries the header and only the start of this row, which is longer than
    # a read chunk.
    row_lines = [
        compact_json_line(['x' * (2 * remote_query.REMOTE_QUERY_STREAM_CHUNK_BYTES)]),
        compact_json_line(['y']),
    ]
    clickhouse_client = FakeClickhouseClient(
        raw_stream_body(compact_json_line(('s',)), compact_json_line(('String',)), *row_lines)
    )
    fake = FakeUploadClient()

    events = collect_events(valid_request(), make_check(), upload_client=fake, clickhouse_client=clickhouse_client)

    assert_success(events)
    assert assembled_pages(fake) == {0: b'\n'.join(row_lines) + b'\n'}


@pytest.mark.parametrize(
    'columns, expected',
    [
        # `["a"]` becomes `{"a":...}`: the key, its colon and comma, and the outer braces.
        ([('a', 'String')], len('"a"') + 3 + 2),
        # Decimal and wide-integer values gain the two quotes intake writes around their text.
        ([('a', 'Decimal(10, 2)'), ('b', 'Nullable(UInt64)'), ('c', 'UInt32')], 3 * (len('"a"') + 3) + 2 + 2 * 2),
        ([('é', 'String')], len('"é"'.encode()) + 3 + 2),
    ],
)
def test_row_overhead_counts_keys_and_quoted_numbers(columns, expected):
    result = remote_query.build_columns([name for name, _ in columns], [type_string for _, type_string in columns])
    assert remote_query.row_overhead(result) == expected


def test_base_type_name_peels_wrappers():
    assert remote_query.base_type_name('Nullable(LowCardinality(String))') == 'String'
    # Wrappers peel transitively, through SimpleAggregateFunction's second argument too.
    assert remote_query.base_type_name('SimpleAggregateFunction(any, Nullable(UInt8))') == 'UInt8'


@pytest.mark.parametrize(
    'type_string, expected',
    [
        ('UInt64', 'integer'),
        ('Int128', 'integer'),
        ('Nullable(UInt64)', 'integer'),
        ('LowCardinality(Nullable(Int128))', 'integer'),
        ('SimpleAggregateFunction(sum, UInt64)', 'integer'),
        ('Decimal(10, 2)', 'decimal'),
        ('Decimal128(4)', 'decimal'),
        ('Nullable(Decimal(38, 10))', 'decimal'),
        ('Float64', 'float'),
        ('Nullable(Float32)', 'float'),
        ('Bool', 'boolean'),
        ('String', 'string'),
        ('FixedString(16)', 'string'),
        ('Date', 'temporal'),
        ('Date32', 'temporal'),
        ('DateTime64(3)', 'temporal'),
        ('UUID', 'string'),
        ("Enum8('a' = 1)", 'string'),
        ('IPv4', 'vendor'),
        ('IPv6', 'vendor'),
        ('AggregateFunction(any, UInt8)', 'vendor'),
        ('Point', 'vendor'),
    ],
)
def test_logical_type_mapping_is_deterministic(type_string, expected):
    assert remote_query.logical_type_for_type_string(type_string) == expected
