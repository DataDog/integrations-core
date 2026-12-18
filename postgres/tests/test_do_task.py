# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
from __future__ import annotations

import threading

import psycopg
import pytest

from datadog_checks.postgres import PostgreSql
from datadog_checks.postgres.do_query import DOQuerySession, StatementTimeoutError
from datadog_checks.postgres.do_task import (
    CONNECT_TIMEOUT_SECONDS,
    MAX_EVENT_BYTES,
    ChunkEmitError,
    PostgresTaskCheck,
    RowTooLargeError,
    _error_result,
    _to_text,
)

from .do_fakes import FakeConnection, FakeServerCursor, FakeSQLStateError

TASK_ID = '3f1c2a9e-8b7d-4c1e-9f2a-6d5e4c3b2a10'
CONFIG_ID = f'do-postgres-once-{TASK_ID}'


def _statement(
    stmt_id: str = 's0',
    dbname: str = 'shop',
    query: str = 'SELECT 1 AS one',
    timeout_seconds: int = 30,
    max_rows: int = 100,
) -> dict:
    return {
        'id': stmt_id,
        'dbname': dbname,
        'query': query,
        'timeout_seconds': timeout_seconds,
        'max_rows': max_rows,
    }


def _task_instance(statements: list[dict], **overrides) -> dict:
    instance = {
        'host': 'pg.internal',
        'port': 5432,
        'username': 'datadog',
        'password': 'secret',
        'dbname': 'postgres',
        'tags': ['custom:tag'],
        'do_task': {
            'config_id': CONFIG_ID,
            'task_id': TASK_ID,
            'statements': statements,
        },
    }
    instance.update(overrides)
    return instance


def _events(aggregator) -> list[dict]:
    return aggregator.get_event_platform_events('do-query-results')


def _patch_connect(monkeypatch, factory):
    connect_calls = []

    def fake_connect(**kwargs):
        connect_calls.append(kwargs)
        return factory(kwargs)

    monkeypatch.setattr('datadog_checks.postgres.do_task.TokenAwareConnection.connect', fake_connect)
    monkeypatch.setattr(
        'datadog_checks.postgres.do_task.DOQuerySession',
        lambda conn, **kw: DOQuerySession(conn, server_cursor_cls=FakeServerCursor, **kw),
    )
    return connect_calls


def test_postgresql_new_dispatches_task_instances_without_regular_check_setup(aggregator):
    check = PostgreSql('postgres', {}, [_task_instance([_statement()])])

    assert isinstance(check, PostgresTaskCheck)
    assert not hasattr(check, 'db_pool')
    assert not hasattr(check, 'health')
    assert aggregator.get_event_platform_events('dbm-health') == []
    assert aggregator.service_checks('postgres.can_connect') == []


def test_task_runs_statements_reuses_same_db_conn_and_switches_on_dbname(aggregator, monkeypatch):
    conns: list[FakeConnection] = []
    plans_by_db = {
        'shop': [
            {'columns': ['a', 'b'], 'rows': [('1', None), (b'hi', memoryview(b'mv'))]},
            {'columns': ['n'], 'rows': [(42,)]},
        ],
        'analytics': [
            {'columns': ['v'], 'rows': [('ok',)]},
        ],
    }

    def factory(kwargs):
        dbname = kwargs['dbname']
        conn = FakeConnection(plans_by_db[dbname], dbname=dbname)
        conns.append(conn)
        return conn

    connect_calls = _patch_connect(monkeypatch, factory)

    check = PostgreSql(
        'postgres',
        {},
        [
            _task_instance(
                [
                    _statement('s0', dbname='shop'),
                    _statement('s1', dbname='shop'),
                    _statement('s2', dbname='analytics'),
                ]
            )
        ],
    )
    check.check({})

    # s0 and s1 shared one connection to shop; switching to analytics closed shop first.
    assert [c['dbname'] for c in connect_calls] == ['shop', 'analytics']
    assert all(c['prepare_threshold'] is None and c['autocommit'] is True for c in connect_calls)
    assert all(c['connect_timeout'] == CONNECT_TIMEOUT_SECONDS for c in connect_calls)
    assert all(conn.closed for conn in conns)

    events = _events(aggregator)
    chunks = [e for e in events if e['kind'] == 'chunk']
    finals = [e for e in events if e['kind'] == 'final']
    assert len(chunks) == 3
    assert len(finals) == 3

    assert chunks[0]['rows'] == [['1', None], ['hi', 'mv']]
    assert chunks[0]['db_type'] == 'postgres'
    assert chunks[0]['db_host'] == 'pg.internal'
    assert chunks[0]['db_port'] == 5432
    assert finals[0]['status'] == 'success'
    assert finals[0]['columns'] == ['a', 'b']
    assert finals[0]['row_count'] == 2
    assert finals[0]['chunk_count'] == 1
    assert finals[0]['result_id'] == chunks[0]['result_id']
    assert finals[2]['db_name'] == 'analytics'

    # No integration metrics or postgres.can_connect service check; only dd.postgres.do_task.statements.
    assert aggregator.service_checks('postgres.can_connect') == []
    assert aggregator.metric_names == ['dd.postgres.do_task.statements']


def test_connect_failure_isolates_failing_dbname_and_caches_it(aggregator, monkeypatch):
    conns: list[FakeConnection] = []

    def factory(kwargs):
        if kwargs['dbname'] == 'missing_db':
            raise psycopg.OperationalError('FATAL: database "missing_db" does not exist')
        conn = FakeConnection([{'columns': ['ok'], 'rows': [('yes',)]}], dbname=kwargs['dbname'])
        conns.append(conn)
        return conn

    connect_calls = _patch_connect(monkeypatch, factory)

    check = PostgreSql(
        'postgres',
        {},
        [
            _task_instance(
                [
                    _statement('s0', dbname='missing_db'),
                    _statement('s1', dbname='shop'),
                    _statement('s2', dbname='missing_db'),
                ]
            )
        ],
    )
    check.check({})

    # missing_db was only dialed once even though two statements targeted it.
    assert [c['dbname'] for c in connect_calls] == ['missing_db', 'shop']
    finals = [e for e in _events(aggregator) if e['kind'] == 'final']
    assert [f['statement_id'] for f in finals] == ['s0', 's1', 's2']
    assert finals[0]['status'] == 'error'
    assert finals[0]['error_kind'] == 'connection_error'
    assert finals[0]['error_code'] is None
    assert finals[1]['status'] == 'success'
    assert finals[1]['row_count'] == 1
    assert finals[2]['status'] == 'error'
    assert finals[2]['error_kind'] == 'connection_error'


def test_sql_ascii_connection_registers_text_loader(aggregator, monkeypatch):
    conns: list[FakeConnection] = []

    def factory(kwargs):
        conn = FakeConnection([{'columns': ['v'], 'rows': [('ok',)]}], encoding='SQL_ASCII', dbname=kwargs['dbname'])
        conns.append(conn)
        return conn

    _patch_connect(monkeypatch, factory)

    check = PostgreSql('postgres', {}, [_task_instance([_statement()], query_encodings=['latin1', 'utf-8'])])
    check.check({})

    registered_types = [t for t, _ in conns[0].adapters.registered]
    assert registered_types == ['text', 'varchar', 'name', 'regclass']
    assert conns[0].adapters.registered[0][1].encodings == ['latin1', 'utf-8']


def test_chunk_splitting_and_row_too_large(aggregator, monkeypatch):
    # Shrink MAX_EVENT_BYTES so chunking and RowTooLargeError trigger deterministically on small rows.
    monkeypatch.setattr('datadog_checks.postgres.do_task.MAX_EVENT_BYTES', 500)
    conn = FakeConnection(
        [
            {'columns': ['v'], 'rows': [('a' * 80,), ('b' * 80,), ('c' * 80,)]},
            {'columns': ['v'], 'rows': [('x' * 600,)]},
        ]
    )
    _patch_connect(monkeypatch, lambda _: conn)

    check = PostgreSql('postgres', {}, [_task_instance([_statement('s0'), _statement('s1')])])
    check.check({})

    events = _events(aggregator)
    s0_chunks = [e for e in events if e['statement_id'] == 's0' and e['kind'] == 'chunk']
    s0_final = next(e for e in events if e['statement_id'] == 's0' and e['kind'] == 'final')
    s1_final = next(e for e in events if e['statement_id'] == 's1' and e['kind'] == 'final')

    assert len(s0_chunks) >= 2
    assert [c['chunk_index'] for c in s0_chunks] == list(range(len(s0_chunks)))
    assert s0_final['chunk_count'] == len(s0_chunks)
    assert s0_final['row_count'] == 3
    assert s1_final['status'] == 'error'
    assert s1_final['error_kind'] == 'row_too_large'
    assert s1_final['error_code'] is None
    assert MAX_EVENT_BYTES == 4 * 1024 * 1024


def test_cancel_invokes_cancel_safe_and_suppresses_final_event(aggregator, monkeypatch):
    cancel_called = threading.Event()

    class CancellingConn(FakeConnection):
        def cancel_safe(self, *, timeout: float | None = None) -> None:
            super().cancel_safe(timeout=timeout)
            cancel_called.set()

    check: PostgresTaskCheck | None = None

    def trigger_cancel(_pos):
        assert check is not None
        check.cancel()
        raise FakeSQLStateError('canceling statement due to user request', '57014')

    conn = CancellingConn(
        [
            {'columns': ['v'], 'rows': [('1',)], 'fetch_hook': trigger_cancel},
            {'columns': ['v'], 'rows': [('2',)]},
        ]
    )
    _patch_connect(monkeypatch, lambda _: conn)

    check = PostgreSql('postgres', {}, [_task_instance([_statement('s0'), _statement('s1')])])
    check.check({})

    assert cancel_called.wait(timeout=2.0)
    assert _events(aggregator) == []
    assert conn.closed is True


@pytest.mark.parametrize(
    ('error', 'connecting', 'want_kind', 'want_code'),
    [
        (
            FakeSQLStateError('canceling statement due to statement timeout', '57014'),
            False,
            'statement_timeout',
            '57014',
        ),
        (StatementTimeoutError(1000), False, 'statement_timeout', '57014'),
        (FakeSQLStateError('canceling statement due to lock timeout', '55P03'), False, 'lock_timeout', '55P03'),
        (FakeSQLStateError('terminating connection', '57P01'), False, 'connection_error', '57P01'),
        (FakeSQLStateError('connection failure', '08006'), False, 'connection_error', '08006'),
        (psycopg.InterfaceError('connection closed'), False, 'connection_error', None),
        (psycopg.OperationalError('connection refused'), True, 'connection_error', None),
        (FakeSQLStateError('cannot execute INSERT in a read-only transaction', '25006'), False, 'sql_error', '25006'),
        (FakeSQLStateError('relation "nope" does not exist', '42P01'), False, 'sql_error', '42P01'),
        (RowTooLargeError(0, 5_000_000), False, 'row_too_large', None),
        (ChunkEmitError(0), False, 'emit_error', None),
    ],
)
def test_error_classification(error, connecting, want_kind, want_code):
    result = _error_result(error, 0.25, connecting=connecting)
    assert result['status'] == 'error'
    assert result['error_kind'] == want_kind
    assert result['error_code'] == want_code


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        (None, None),
        ('abc', 'abc'),
        (b'raw', 'raw'),
        (bytearray(b'ba'), 'ba'),
        (memoryview(b'mv'), 'mv'),
        (b'\xff\xfe', '\ufffd\ufffd'),
        (123, '123'),
    ],
)
def test_to_text(value, expected):
    assert _to_text(value) == expected
