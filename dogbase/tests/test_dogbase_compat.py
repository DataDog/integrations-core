# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Tests for Dogbase-specific capabilities and custom-engine wire-protocol compatibility."""

from __future__ import annotations

import json
import struct
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import pytest

from datadog_checks.dogbase import DogbaseCheck
from datadog_checks.dogbase.config import sanitize
from datadog_checks.dogbase.utils import ErrorSanitizer, HostingType, extract_system_table_name, is_missing_table_error

pytestmark = pytest.mark.unit


def _encode_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _encode_string(s: str) -> bytes:
    raw = s.encode('utf-8')
    return _encode_varint(len(raw)) + raw


def _encode_native_block(columns: list[tuple[str, str, list]]) -> bytes:
    """Encode a ClickHouse HTTP `FORMAT Native` block for String / Int64 / UInt64 columns."""
    num_cols = len(columns)
    num_rows = len(columns[0][2]) if columns else 0
    buf = bytearray()
    buf += _encode_varint(num_cols)
    buf += _encode_varint(num_rows)
    for col_name, col_type, values in columns:
        buf += _encode_string(col_name)
        buf += _encode_string(col_type)
        if col_type == 'String':
            for v in values:
                buf += _encode_string(str(v))
        elif col_type == 'Int64':
            for v in values:
                buf += struct.pack('<q', int(v))
        elif col_type == 'UInt64':
            for v in values:
                buf += struct.pack('<Q', int(v))
        elif col_type == 'UInt8':
            for v in values:
                buf += struct.pack('<B', int(v))
        else:
            raise ValueError(f'Unsupported Native column type in test harness: {col_type}')
    return bytes(buf)


class _DogbaseWireProtocolHandler(BaseHTTPRequestHandler):
    """Minimal ClickHouse HTTP wire-protocol server simulating a Dogbase custom-engine node.

    Exposes only a subset of ClickHouse system tables (no MergeTree `parts`, `merges`,
    `mutations`, `replication_queue`, `asynchronous_metrics`, or `errors`) and validates
    Bearer token and custom headers on every request.
    """

    expected_bearer: str | None = None
    expected_headers: dict[str, str] = {}
    received_headers: list[dict[str, str]] = []
    executed_queries: list[str] = []
    server_version: str = '0.9.1-dogbase'

    def log_message(self, format, *args):  # noqa: A002
        return

    def _check_auth(self) -> bool:
        headers_lower = {k.lower(): v for k, v in self.headers.items()}
        self.__class__.received_headers.append(headers_lower)
        if self.expected_bearer:
            if headers_lower.get('authorization') != f'Bearer {self.expected_bearer}':
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'Unauthorized: invalid bearer token')
                return False
        for k, v in self.expected_headers.items():
            if headers_lower.get(k.lower()) != v:
                self.send_response(403)
                self.end_headers()
                self.wfile.write(f'Forbidden: missing header {k}'.encode())
                return False
        return True

    def _send_tsv(self, body: str, status: int = 200):
        payload = body.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/tab-separated-values; charset=UTF-8')
        self.send_header('X-ClickHouse-Timezone', 'UTC')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _send_native(self, columns: list[tuple[str, str, list]]):
        payload = _encode_native_block(columns) if columns and columns[0][2] else b''
        self.send_response(200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('X-ClickHouse-Format', 'Native')
        self.send_header('X-ClickHouse-Timezone', 'UTC')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path.startswith('/ping'):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'Ok.\n')
            return
        self.do_POST()

    def do_POST(self):
        if not self._check_auth():
            return
        length = int(self.headers.get('Content-Length', '0'))
        body = self.rfile.read(length).decode('utf-8', errors='replace').strip()
        if body:
            self.__class__.executed_queries.append(body)

        upper = body.upper()
        if 'VERSION()' in upper and 'TIMEZONE()' in upper:
            self._send_tsv(f'{self.server_version}\tUTC\n')
        elif 'SELECT 1' in upper and 'FORMAT' not in upper:
            self._send_tsv('1\n')
        elif 'SELECT VERSION()' in upper:
            self._send_tsv(f'{self.server_version}\n')
        elif 'SELECT TIMEZONE()' in upper:
            self._send_tsv('UTC\n')
        elif 'FROM SYSTEM.SETTINGS' in upper and 'SELECT NAME' in upper:
            # clickhouse-connect startup settings probe
            self._send_native([])
        elif "FROM SYSTEM.TABLES WHERE DATABASE = 'SYSTEM'" in upper:
            # Dogbase exposes metrics, events, tables, and columns,
            # but NOT MergeTree-only parts/merges/mutations/replication_queue/asynchronous_metrics.
            self._send_native([('name', 'String', ['metrics', 'events', 'tables', 'columns'])])
        elif 'FROM SYSTEM.METRICS' in upper:
            self._send_native(
                [
                    ('value', 'Int64', [3, 2, 1048576]),
                    ('metric', 'String', ['Query', 'HTTPConnection', 'MemoryTracking']),
                ]
            )
        elif 'FROM SYSTEM.EVENTS' in upper:
            self._send_native(
                [
                    ('value', 'UInt64', [42, 30, 12]),
                    ('event', 'String', ['Query', 'SelectQuery', 'InsertQuery']),
                ]
            )
        elif 'SELECT HOSTNAME()' in upper:
            self._send_native([('hostName()', 'String', ['dogbase-cell-01'])])
        elif 'FROM SYSTEM.MACROS' in upper or 'FROM SYSTEM.CLUSTERS' in upper:
            self._send_native([])
        elif 'SELECT TOUNIXTIMESTAMP64MICRO' in upper:
            self._send_native([('ts', 'Int64', [1765390000000000])])
        else:
            self._send_tsv('Code: 60. DB::Exception: Table not found (UNKNOWN_TABLE)\n', status=404)


@pytest.fixture
def dogbase_http_server():
    _DogbaseWireProtocolHandler.expected_bearer = 'dogbase-secret-token-123'
    _DogbaseWireProtocolHandler.expected_headers = {'X-Dogbase-Org': 'org-preview-42'}
    _DogbaseWireProtocolHandler.received_headers = []
    _DogbaseWireProtocolHandler.executed_queries = []
    server = HTTPServer(('127.0.0.1', 0), _DogbaseWireProtocolHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield port, _DogbaseWireProtocolHandler
    finally:
        server.shutdown()
        server.server_close()


def test_dogbase_bearer_auth_and_graceful_system_table_degradation(aggregator, dd_run_check, dogbase_http_server):
    """Connects over real HTTP with Bearer token + custom headers and degrades cleanly on Dogbase table subset."""
    port, handler = dogbase_http_server
    instance = {
        'server': '127.0.0.1',
        'port': port,
        'access_token': 'dogbase-secret-token-123',
        'custom_headers': {'X-Dogbase-Org': 'org-preview-42'},
        'use_legacy_queries': False,
        'use_advanced_queries': True,
        'dbm': True,
        'parts_and_merges': {'enabled': True, 'run_sync': True},
        'query_metrics': {'enabled': False},
        'query_samples': {'enabled': False},
        'query_completions': {'enabled': False},
        'query_errors': {'enabled': False},
    }

    check = DogbaseCheck('dogbase', {}, [instance])
    dd_run_check(check)

    # Connectivity reported as a gauge metric with zero service checks (new-integration policy).
    aggregator.assert_metric('dogbase.can_connect', value=1, count=1)
    assert aggregator.service_checks('dogbase.can_connect') == []

    # Metrics from discovered tables (system.metrics, system.events) are emitted with hosting_type:dogbase-cloud.
    aggregator.assert_metric('dogbase.metrics.Query', value=3)
    aggregator.assert_metric('dogbase.metrics.HTTPConnection', value=2)
    aggregator.assert_metric('dogbase.metrics.MemoryTracking', value=1048576)
    aggregator.assert_metric('dogbase.events.Query.total', value=42)
    aggregator.assert_metric_has_tag('dogbase.metrics.Query', f'hosting_type:{HostingType.CLOUD}')

    # Absent ClickHouse-only tables (parts, merges, mutations, replication_queue, asynchronous_metrics)
    # were skipped cleanly with zero parts_and_merges error metrics.
    aggregator.assert_metric('dd.dogbase.parts_and_merges.error', count=0)
    assert not any('system.parts' in q.lower() for q in handler.executed_queries)
    assert not any('system.asynchronous_metrics' in q.lower() for q in handler.executed_queries)

    # Verify database_instance metadata payload carries dbms=dogbase and hosting_type=dogbase-cloud.
    meta_events = aggregator.get_event_platform_events('dbm-metadata')
    assert len(meta_events) >= 1
    db_inst = next(e for e in meta_events if e.get('kind') == 'database_instance')
    assert db_inst['dbms'] == 'dogbase'
    assert db_inst['dbms_version'] == '0.9.1-dogbase'
    assert db_inst['metadata']['hosting_type'] == HostingType.CLOUD


def test_dogbase_connection_failure_emits_zero_gauge_and_scrubs_secrets(aggregator):
    """When connection fails, dogbase.can_connect is 0 and access_token/headers are scrubbed from errors."""
    instance = {
        'server': '127.0.0.1',
        'port': 8123,
        'password': 'pw-secret',
        'access_token': 'tok-secret-999',
        'custom_headers': {'X-API-Key': 'hdr-secret-888', 'X-Dogbase-Org': 'org-1'},
    }
    check = DogbaseCheck('dogbase', {}, [instance])

    with mock.patch(
        'clickhouse_connect.get_client',
        side_effect=RuntimeError('auth failed for pw-secret tok-secret-999 hdr-secret-888'),
    ):
        with pytest.raises(RuntimeError) as exc_info:
            check.connect()

    msg = str(exc_info.value)
    assert 'pw-secret' not in msg
    assert 'tok-secret-999' not in msg
    assert 'hdr-secret-888' not in msg
    aggregator.assert_metric('dogbase.can_connect', value=0, count=1)
    assert aggregator.service_checks('dogbase.can_connect') == []

    # Config sanitization for health events also redacts secrets while keeping non-sensitive headers.
    sanitized = sanitize(check._config)
    assert sanitized['password'] == '***'
    assert sanitized['access_token'] == '***'
    assert sanitized['custom_headers']['X-API-Key'] == '***'
    assert sanitized['custom_headers']['X-Dogbase-Org'] == 'org-1'


@pytest.mark.parametrize(
    'query_log_table,processes_table,expected_ql,expected_proc',
    [
        ('query_log', 'processes', 'system.query_log', 'system.processes'),
        (
            'dogbase_query_history',
            'dogbase_active_queries',
            'system.dogbase_query_history',
            'system.dogbase_active_queries',
        ),
        ('den_meta.query_history', 'den_meta.running_queries', 'den_meta.query_history', 'den_meta.running_queries'),
    ],
)
def test_custom_system_table_overrides(query_log_table, processes_table, expected_ql, expected_proc):
    """Custom query_log_table and processes_table overrides resolve unqualified and qualified names."""
    check = DogbaseCheck(
        'dogbase',
        {},
        [
            {
                'server': 'dogbase.internal',
                'query_log_table': query_log_table,
                'processes_table': processes_table,
            }
        ],
    )
    assert check.get_system_table('query_log') == expected_ql
    assert check.get_system_table('processes') == expected_proc


@pytest.mark.parametrize(
    'exc_msg,expected',
    [
        ('Code: 60. DB::Exception: Table system.parts does not exist (UNKNOWN_TABLE)', True),
        ("DataFusion error: Error during planning: table 'system.merges' not found", True),
        ('no such table: system.mutations', True),
        ('Connection timed out while reading socket', False),
    ],
)
def test_is_missing_table_error(exc_msg, expected):
    assert is_missing_table_error(Exception(exc_msg)) is expected


def test_extract_system_table_name():
    assert extract_system_table_name('SELECT value, metric FROM system.metrics') == 'metrics'
    assert extract_system_table_name("SELECT value FROM clusterAllReplicas('default', system.events)") == 'events'
    assert extract_system_table_name('SELECT 1') is None


def test_error_sanitizer_scrubs_all_configured_secrets():
    sanitizer = ErrorSanitizer(
        password='p1',
        access_token='t2',
        custom_headers={'Authorization': 'Bearer b3', 'X-Tenant': 'visible'},
    )
    scrubbed = sanitizer.scrub('failed p1 t2 Bearer b3 visible')
    assert 'p1' not in scrubbed
    assert 't2' not in scrubbed
    assert 'b3' not in scrubbed
    assert 'visible' in scrubbed


def test_config_health_event_contains_sanitized_dogbase_config(aggregator):
    """Initialization health event reports Dogbase features without leaking tokens."""
    check = DogbaseCheck(
        'dogbase',
        {},
        [
            {
                'server': 'dogbase.example.com',
                'dbm': True,
                'access_token': 'super-secret-bearer',
            }
        ],
    )
    assert check._config.dbm is True
    health_events = aggregator.get_event_platform_events('dbm-health')
    assert len(health_events) >= 1
    serialized = json.dumps(health_events)
    assert 'super-secret-bearer' not in serialized
