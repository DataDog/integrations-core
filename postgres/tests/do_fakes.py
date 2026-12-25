# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
"""Fakes for PostgreSQL Data Observability query and task unit tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class FakeTransaction:
    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn
        self.entered = False
        self.exited_with: tuple[Any, Any, Any] | None = None

    def __enter__(self) -> FakeTransaction:
        self.entered = True
        self._conn.transactions.append(self)
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        self.exited_with = (exc_type, exc_val, exc_tb)
        if self._conn.tx_exit_error is not None:
            raise self._conn.tx_exit_error
        return False


class FakeSetupCursor:
    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn

    def execute(self, query: str, params: Any = None) -> None:
        self._conn.setup_queries.append((query, params))

    def __enter__(self) -> FakeSetupCursor:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        return False


class FakeServerCursor:
    """Fake psycopg.ServerCursor that yields rows in fetchmany() slices."""

    def __init__(self, conn: FakeConnection, name: str = '') -> None:
        self.conn = conn
        self.name = name
        self.description: list[tuple[Any, ...]] | None = None
        self.closed = False
        self._rows: list[tuple[Any, ...]] = []
        self._pos = 0
        self._fetch_hook: Callable[[int], None] | None = None
        conn.server_cursors.append(self)

    def execute(self, query: str, params: Any = None, *, binary: bool | None = None, **kwargs: Any) -> FakeServerCursor:
        if kwargs:
            raise TypeError(f'keyword not supported: {list(kwargs)[0]}')
        self.conn.executed.append((self.name, query))
        plan = self.conn.next_plan()
        if plan.get('execute_error') is not None:
            raise plan['execute_error']
        columns = plan.get('columns')
        self.description = [(col,) for col in columns] if columns is not None else None
        self._rows = list(plan.get('rows', []))
        self._pos = 0
        self._fetch_hook = plan.get('fetch_hook')
        return self

    def fetchmany(self, size: int = 1) -> list[tuple[Any, ...]]:
        if self._fetch_hook is not None:
            self._fetch_hook(self._pos)
        batch = self._rows[self._pos : self._pos + size]
        self._pos += len(batch)
        return batch

    def close(self) -> None:
        self.closed = True


class FakeConnectionInfo:
    def __init__(self, encoding: str = 'utf-8') -> None:
        self.encoding = encoding


class FakeAdapters:
    def __init__(self) -> None:
        self.registered: list[tuple[str, Any]] = []

    def register_loader(self, type_name: str, loader: Any) -> None:
        self.registered.append((type_name, loader))


class FakeConnection:
    def __init__(
        self,
        plans: list[dict[str, Any]] | None = None,
        *,
        encoding: str = 'utf-8',
        dbname: str = 'shop',
    ) -> None:
        self.dbname = dbname
        self.info = FakeConnectionInfo(encoding=encoding)
        self.adapters = FakeAdapters()
        self.cursor_factory: Any = None
        self.broken = False
        self.closed = False
        self.cancel_calls: list[float | None] = []
        self.setup_queries: list[tuple[str, Any]] = []
        self.executed: list[tuple[str, str]] = []
        self.transactions: list[FakeTransaction] = []
        self.server_cursors: list[FakeServerCursor] = []
        self.tx_exit_error: Exception | None = None
        self._plans = list(plans or [])

    def next_plan(self) -> dict[str, Any]:
        if not self._plans:
            return {'columns': ['ok'], 'rows': [('1',)]}
        return self._plans.pop(0)

    def transaction(self) -> FakeTransaction:
        return FakeTransaction(self)

    def cursor(self) -> FakeSetupCursor:
        return FakeSetupCursor(self)

    def cancel_safe(self, *, timeout: float | None = None) -> None:
        self.cancel_calls.append(timeout)

    def close(self) -> None:
        self.closed = True


class FakeSQLStateError(Exception):
    """Exception carrying a PostgreSQL SQLSTATE attribute for unit tests."""

    def __init__(self, message: str, sqlstate: str | None) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate
