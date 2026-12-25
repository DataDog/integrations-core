# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
from __future__ import annotations

import psycopg
import pytest

from datadog_checks.postgres.cursor import CommenterServerCursor
from datadog_checks.postgres.do_query import (
    TIMEOUT_REFRESH_INTERVAL_SECONDS,
    DOQuerySession,
    NoResultSetError,
    StatementTimeoutError,
)

from .do_fakes import FakeConnection, FakeServerCursor


def test_stream_configures_read_only_utc_and_stops_at_max_rows():
    conn = FakeConnection([{'columns': ['id'], 'rows': [(str(i),) for i in range(25)]}])
    session = DOQuerySession(conn, set_utc=True, server_cursor_cls=FakeServerCursor)

    columns, batches = session.stream('SELECT id FROM items', timeout_ms=5000, max_rows=10, batch_rows=4)
    got = list(batches)

    assert columns == ['id']
    assert [len(b) for b in got] == [4, 4, 2]
    assert conn.setup_queries == [
        ('SET TRANSACTION READ ONLY', None),
        (
            "SELECT set_config('TimeZone', 'UTC', true), "
            "set_config('statement_timeout', %s, true), "
            "set_config('cursor_tuple_fraction', '1.0', true)",
            ('5000',),
        ),
    ]
    assert conn.server_cursors[0].closed is True
    assert conn.transactions[0].exited_with == (None, None, None)
    assert session.usable is True


def test_stream_omits_utc_when_disabled_and_clamps_zero_timeout():
    conn = FakeConnection([{'columns': ['n'], 'rows': []}])
    session = DOQuerySession(conn, set_utc=False, server_cursor_cls=FakeServerCursor)

    columns, batches = session.stream('SELECT 1 AS n WHERE false', timeout_ms=0, max_rows=10)
    assert columns == ['n']
    assert list(batches) == []
    assert conn.setup_queries[1] == (
        "SELECT set_config('statement_timeout', %s, true), set_config('cursor_tuple_fraction', '1.0', true)",
        ('1',),
    )


def test_stream_raises_no_result_set_and_rolls_back_transaction():
    conn = FakeConnection([{'columns': None, 'rows': []}])
    session = DOQuerySession(conn, server_cursor_cls=FakeServerCursor)

    with pytest.raises(NoResultSetError):
        session.stream('DO $$ BEGIN END $$', timeout_ms=1000, max_rows=10)

    assert len(conn.transactions) == 1
    assert conn.transactions[0].exited_with is not None
    assert conn.transactions[0].exited_with[0] is NoResultSetError
    assert session.usable is True


def test_stream_refreshes_statement_timeout_across_slow_fetches(monkeypatch):
    clock = [100.0]

    def fake_monotonic():
        return clock[0]

    def slow_fetch(pos):
        clock[0] += TIMEOUT_REFRESH_INTERVAL_SECONDS + 0.1

    monkeypatch.setattr('datadog_checks.postgres.do_query.time.monotonic', fake_monotonic)

    conn = FakeConnection([{'columns': ['id'], 'rows': [(str(i),) for i in range(10)], 'fetch_hook': slow_fetch}])
    session = DOQuerySession(conn, server_cursor_cls=FakeServerCursor)

    _, batches = session.stream('SELECT id FROM slow', timeout_ms=1000, max_rows=10, batch_rows=2)
    with pytest.raises(StatementTimeoutError) as exc_info:
        list(batches)

    assert exc_info.value.sqlstate == '57014'
    refresh_calls = [q for q in conn.setup_queries if q[0] == "SELECT set_config('statement_timeout', %s, true)"]
    assert len(refresh_calls) >= 1
    assert int(refresh_calls[0][1][0]) < 1000


def test_stream_marks_session_unusable_when_connection_breaks():
    conn = FakeConnection([{'columns': ['a'], 'rows': [('1',)]}])
    conn.broken = True
    session = DOQuerySession(conn, server_cursor_cls=FakeServerCursor)

    _, batches = session.stream('SELECT 1 AS a', timeout_ms=1000, max_rows=10)
    assert list(batches) == [[('1',)]]
    assert session.usable is False


def test_commenter_server_cursor_prepends_agent_comment_without_unsupported_kwargs(monkeypatch):
    captured = {}

    def fake_super_execute(self, query, params=None, *, binary=None, **kwargs):
        if kwargs:
            raise TypeError(f'keyword not supported: {list(kwargs)[0]}')
        captured['query'] = query
        captured['params'] = params
        captured['binary'] = binary
        return self

    monkeypatch.setattr(psycopg.ServerCursor, 'execute', fake_super_execute)
    cursor = object.__new__(CommenterServerCursor)
    cursor._closed = True
    cursor.execute('SELECT 1')

    assert captured['query'] == "/* service='datadog-agent' */ SELECT 1"
    assert captured['params'] is None
    assert captured['binary'] is None
