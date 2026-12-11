# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
"""Running Data Observability SQL on PostgreSQL using a server-side cursor."""

from __future__ import annotations

import math
import sys
import time
import uuid
from collections.abc import Generator
from typing import Any

import psycopg

from .cursor import CommenterServerCursor

# Hard cap on the rows one monitor query returns. One-off tasks have their own cap,
# MAX_TASK_STATEMENT_ROWS in do_task.py.
MAX_RESULT_ROWS = 10_000

# Rows read per fetchmany() call when streaming, so a large result is never held in memory at once.
FETCH_BATCH_ROWS = 1_000

# Minimum wall-clock interval before refreshing PostgreSQL's transaction-local statement_timeout
# between FETCH calls. Avoids extra round trips on fast streaming queries while keeping slow
# multi-batch queries bounded to their total timeout.
TIMEOUT_REFRESH_INTERVAL_SECONDS = 0.25


class NoResultSetError(psycopg.errors.ProgrammingError):
    """The query ran but returned no result set. Only SELECT statements are supported."""

    def __init__(self) -> None:
        super().__init__("Query returned no result set — only SELECT statements are supported")


class StatementTimeoutError(Exception):
    """Total wall-clock timeout exceeded across server-side cursor FETCH batches."""

    error_kind = 'statement_timeout'
    sqlstate = '57014'

    def __init__(self, timeout_ms: int) -> None:
        super().__init__(f'canceling statement due to statement timeout ({timeout_ms}ms)')


class DOQuerySession:
    """
    Runs Data Observability SQL on a dedicated PostgreSQL connection (bound to one database).

    Each statement runs inside a `READ ONLY` transaction using a server-side `NO SCROLL` cursor
    (`CommenterServerCursor`) with transaction-local `statement_timeout`, `cursor_tuple_fraction`,
    and optional UTC `TimeZone`. Using a server-side cursor streams rows in `FETCH` batches without
    buffering the full result in libpq, stops at `max_rows` without draining unread rows, works
    with PgBouncer transaction pooling (`prepare_threshold=None`), and enforces single-statement
    extended-protocol execution.
    """

    def __init__(self, conn: Any, *, set_utc: bool = True, server_cursor_cls: type = CommenterServerCursor) -> None:
        self.conn = conn
        self._set_utc = set_utc
        self._server_cursor_cls = server_cursor_cls
        # False once transaction cleanup failed or the connection broke; the caller must reconnect.
        self.usable = True

    def run(self, query: str, timeout_ms: int, max_rows: int) -> tuple[list[str], list[tuple]]:
        """Run one query and return its columns and at most `max_rows` rows."""
        columns, batches = self.stream(query, timeout_ms, max_rows, batch_rows=max(1, max_rows))
        return columns, [row for batch in batches for row in batch]

    def stream(
        self, query: str, timeout_ms: int, max_rows: int, batch_rows: int = FETCH_BATCH_ROWS
    ) -> tuple[list[str], Generator[list[tuple], None, None]]:
        """
        Declare a read-only server-side cursor for `query` and return its columns and a generator
        yielding batches of at most `batch_rows` rows, capped at `max_rows` rows in total.

        Errors during setup or DECLARE raise synchronously here; errors while fetching raise from
        the generator. The caller must exhaust or close the generator so the cursor and transaction
        are always closed.
        """
        # PostgreSQL treats statement_timeout = 0 as unlimited, so always clamp to at least 1 ms.
        effective_timeout_ms = max(1, int(timeout_ms))
        effective_max_rows = max(0, int(max_rows))
        effective_batch_rows = max(1, int(batch_rows))

        deadline = time.monotonic() + effective_timeout_ms / 1000.0
        tx = self.conn.transaction()
        tx.__enter__()
        cursor = None
        try:
            self._configure_transaction(effective_timeout_ms)
            cursor_name = f'dd_do_{uuid.uuid4().hex[:16]}'
            cursor = self._server_cursor_cls(self.conn, name=cursor_name)
            cursor.execute(query)
            if cursor.description is None:
                raise NoResultSetError()
            columns = [description[0] for description in cursor.description]
        except Exception:
            exc_info = sys.exc_info()
            self._cleanup(cursor, tx, exc_info)
            raise

        return columns, self._batches(
            tx,
            cursor,
            effective_max_rows,
            effective_batch_rows,
            deadline,
            effective_timeout_ms,
            time.monotonic(),
        )

    def _configure_transaction(self, timeout_ms: int) -> None:
        with self.conn.cursor() as setup_cursor:
            # Read-only at the transaction level works identically on direct Postgres and behind
            # PgBouncer transaction pooling, and blocks writes even inside volatile functions.
            setup_cursor.execute("SET TRANSACTION READ ONLY")
            # set_config(..., true) applies for this transaction only (same scope as SET LOCAL) and
            # accepts bound parameters under psycopg3's extended query protocol.
            # cursor_tuple_fraction=1.0 prevents DECLARE CURSOR from biasing the planner toward
            # fast-startup nested loops over full-scan hash plans.
            if self._set_utc:
                setup_cursor.execute(
                    "SELECT set_config('TimeZone', 'UTC', true), "
                    "set_config('statement_timeout', %s, true), "
                    "set_config('cursor_tuple_fraction', '1.0', true)",
                    (str(timeout_ms),),
                )
            else:
                setup_cursor.execute(
                    "SELECT set_config('statement_timeout', %s, true), "
                    "set_config('cursor_tuple_fraction', '1.0', true)",
                    (str(timeout_ms),),
                )

    def _batches(
        self,
        tx: Any,
        cursor: Any,
        max_rows: int,
        batch_rows: int,
        deadline: float,
        timeout_ms: int,
        last_timeout_set: float,
    ) -> Generator[list[tuple], None, None]:
        read = 0
        exc_info: tuple[Any, Any, Any] = (None, None, None)
        try:
            while read < max_rows:
                now = time.monotonic()
                remaining_ms = math.ceil((deadline - now) * 1000)
                if remaining_ms <= 0:
                    raise StatementTimeoutError(timeout_ms)
                # PostgreSQL resets statement_timeout on every FETCH command. Refresh it with the
                # remaining wall-clock budget whenever enough time has elapsed so a slow streaming
                # query cannot outlive its statement timeout.
                if now - last_timeout_set >= TIMEOUT_REFRESH_INTERVAL_SECONDS:
                    with self.conn.cursor() as timeout_cursor:
                        timeout_cursor.execute("SELECT set_config('statement_timeout', %s, true)", (str(remaining_ms),))
                    last_timeout_set = now

                size = min(batch_rows, max_rows - read)
                batch = cursor.fetchmany(size)
                if batch:
                    read += len(batch)
                    yield batch
                if len(batch) < size:
                    break
        except BaseException:
            exc_info = sys.exc_info()
            raise
        finally:
            self._cleanup(cursor, tx, exc_info)

    def _cleanup(self, cursor: Any, tx: Any, exc_info: tuple[Any, Any, Any]) -> None:
        # On error or aborted transaction, skip explicit CLOSE (Postgres rolls back and closes the
        # cursor automatically when tx.__exit__ runs).
        if cursor is not None and exc_info[0] is None:
            try:
                cursor.close()
            except Exception:
                self.usable = False
        try:
            tx.__exit__(*exc_info)
        except Exception:
            self.usable = False
        if getattr(self.conn, 'broken', False):
            self.usable = False
