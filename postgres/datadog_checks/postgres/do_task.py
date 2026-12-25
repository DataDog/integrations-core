# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
"""
One-off Data Observability tasks for PostgreSQL.

The Agent schedules a separate run-once `postgres` check for each task that Remote Configuration
delivers. That check holds only the connection settings of the matched instance plus a `do_task`
block, so the user's own check is never touched. `PostgreSql.__new__` builds it as a
`PostgresTaskCheck`, which runs each statement once on its own read-only connection and streams
every result as `do-query-results` events: a chunk event each time 4 MiB of rows have been read,
then one final event per execution. The backend joins them back to the task by `task_id`,
`statement_id` and `result_id`.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import TYPE_CHECKING, Any

import psycopg

from datadog_checks.base.checks.db import DatabaseCheck
from datadog_checks.base.utils.format import json

from .config_models.instance import DoTask
from .connection_pool import TokenAwareConnection
from .cursor import CommenterCursor, SQLASCIITextLoader
from .data_observability import EVENT_TRACK_TYPE
from .do_query import DOQuerySession, NoResultSetError, StatementTimeoutError
from .instance_mixin import PostgresInstanceMixin

if TYPE_CHECKING:
    from .config_models.instance import Statement

# Hard cap on the rows one statement returns, whatever its max_rows asks for. The DO_QUERY_ACTIONS
# schema and agenttask enforce the same value.
MAX_TASK_STATEMENT_ROWS = 1_000_000

# Upper bound on one serialized event. Rows are sent in chunks of at most this size, which keeps
# every event well under the intake's per-event limit. A statement with a single row too large for a
# chunk fails.
MAX_EVENT_BYTES = 4 * 1024 * 1024

# Libpq TCP connect timeout so an unreachable host or blackholed endpoint fails promptly instead of
# waiting for the OS TCP SYN timeout.
CONNECT_TIMEOUT_SECONDS = 10

# Bound how long a best-effort protocol-level CancelRequest may block its daemon thread.
CANCEL_REQUEST_TIMEOUT_SECONDS = 2.0

# PostgreSQL SQLSTATE codes that indicate a lost or broken server connection.
# Class 08 (connection exception) is matched by prefix; 57P01/02/03 are server shutdown states.
CONNECTION_ERROR_SQLSTATES = frozenset(('57P01', '57P02', '57P03'))
STATEMENT_TIMEOUT_SQLSTATE = '57014'
LOCK_TIMEOUT_SQLSTATE = '55P03'


class RowTooLargeError(Exception):
    """A row is larger than a chunk event can hold, so the statement's result can't be sent."""

    error_kind = 'row_too_large'

    def __init__(self, row_index: int, row_bytes: int) -> None:
        super().__init__(
            f'Row {row_index} is {row_bytes} bytes encoded, more than the {MAX_EVENT_BYTES} bytes an event can '
            'hold; select fewer or smaller columns'
        )


class ChunkEmitError(Exception):
    """A chunk event could not be sent, so the result the backend receives would be incomplete."""

    error_kind = 'emit_error'

    def __init__(self, chunk_index: int) -> None:
        super().__init__(f'Could not send chunk {chunk_index} of the result; the Agent log has the cause')


class PostgresTaskCheck(PostgresInstanceMixin, DatabaseCheck):
    """
    Runs the statements of one `do_task` once and reports a result for each of them. It sends no
    integration metrics, service checks, health events or DBM data: those would carry the tags of
    the user's own instance, so for example a task that fails to connect would flip that instance's
    `postgres.can_connect` status. Its only output besides the result events is internal
    `dd.postgres.do_task.*` metrics.
    """

    DBMS = 'postgres'
    HA_SUPPORTED = True

    def __init__(self, name: str, init_config: dict[str, Any], instances: list[dict[str, Any]]) -> None:
        super().__init__(name, init_config, instances)
        self._init_instance()
        if self._validation_result.valid is False:
            self.log.error("Configuration validation failed: %s", self._validation_result.errors)
            raise self._validation_result.errors[0]
        self._task = DoTask.model_validate(self.instance['do_task'])
        self._token_provider = self.build_token_provider()
        self._conn_lock = threading.Lock()
        self._session: DOQuerySession | None = None
        self._conn_dbname: str | None = None
        self._metric_tags: list[str] | None = None

    def cancel(self) -> None:
        """
        Signal cancellation and send a best-effort PostgreSQL protocol CancelRequest on a daemon
        thread so an in-flight query aborts immediately without blocking the Agent's cancel hook.
        """
        super().cancel()
        with self._conn_lock:
            session = self._session
            conn = session.conn if session is not None else None
        if conn is not None:
            threading.Thread(
                target=_cancel_connection_quietly,
                args=(conn, self.log),
                daemon=True,
                name=f'do-task-cancel-{self._task.task_id[:8]}',
            ).start()

    def check(self, _: Any) -> None:
        task = self._task
        statements = task.statements
        # Postgres connects per dbname and libpq reports startup errors without a SQLSTATE, so a
        # bad dbname (missing database or missing CONNECT privilege) must not fail statements
        # targeting other dbnames. Cache each failed dbname so repeated statements for it fail fast.
        failed_dbnames: dict[str, dict[str, Any]] = {}
        try:
            for index, statement in enumerate(statements):
                if self.is_cancelled:
                    self.log.debug(
                        "Data Observability task %s cancelled, skipping %d statements",
                        task.task_id,
                        len(statements) - index,
                    )
                    return
                if statement.dbname in failed_dbnames:
                    sender = _ChunkSender(self, statement, str(uuid.uuid4()))
                    self._emit_final(statement, sender, [], failed_dbnames[statement.dbname])
                    continue
                if self._session is None or self._conn_dbname != statement.dbname:
                    self._close()
                    try:
                        self._connect(statement.dbname)
                    except Exception as error:
                        self._close()
                        if self.is_cancelled:
                            return
                        self.log.warning(
                            "Data Observability task %s could not connect to database %r: %s",
                            task.task_id,
                            statement.dbname,
                            error,
                        )
                        result = _error_result(error, 0.0, connecting=True)
                        failed_dbnames[statement.dbname] = result
                        sender = _ChunkSender(self, statement, str(uuid.uuid4()))
                        self._emit_final(statement, sender, [], result)
                        continue
                if not self._run_statement(statement):
                    self.log.debug(
                        "Data Observability task %s cancelled while reading statement %s",
                        task.task_id,
                        statement.id,
                    )
                    return
        finally:
            self._close()

    def _connect(self, dbname: str) -> None:
        conn_args = self.build_connection_args()
        kwargs: dict[str, Any] = conn_args.as_kwargs(dbname=dbname)
        kwargs['autocommit'] = True
        # Disable server-side named prepared statements so ServerCursor works behind PgBouncer in
        # transaction pooling mode while still using the extended query protocol.
        kwargs['prepare_threshold'] = None
        kwargs['connect_timeout'] = CONNECT_TIMEOUT_SECONDS
        if self._token_provider is not None:
            kwargs['token_provider'] = self._token_provider

        conn = TokenAwareConnection.connect(**kwargs)
        try:
            self._configure_connection(conn)
        except Exception:
            _close_quietly(conn, self.log)
            raise
        session = DOQuerySession(conn, set_utc=True)
        with self._conn_lock:
            self._session = session
            self._conn_dbname = dbname

    def _configure_connection(self, conn: Any) -> None:
        encoding = getattr(getattr(conn, 'info', None), 'encoding', '') or ''
        if encoding.lower() in ('ascii', 'sqlascii', 'sql_ascii'):
            encodings = list(self._config.query_encodings or ('utf-8',))

            class _TaskSQLASCIITextLoader(SQLASCIITextLoader):
                pass

            _TaskSQLASCIITextLoader.encodings = encodings
            for typ in ('text', 'varchar', 'name', 'regclass'):
                conn.adapters.register_loader(typ, _TaskSQLASCIITextLoader)
        conn.cursor_factory = CommenterCursor

    def _close(self) -> None:
        with self._conn_lock:
            session = self._session
            self._session = None
            self._conn_dbname = None
        if session is not None:
            _close_quietly(session.conn, self.log)

    def _run_statement(self, statement: Statement) -> bool:
        """
        Run one statement, streaming its rows as chunk events, then send its final event. Returns
        False if the check was cancelled during the statement, in which case no final event is sent.
        """
        session = self._session
        # A new result_id for every execution, so the backend never mixes the chunks of two runs of
        # a statement, for example before and after an Agent restart.
        sender = _ChunkSender(self, statement, str(uuid.uuid4()))
        start = time.time()
        columns: list[str] = []
        try:
            columns, batches = session.stream(
                statement.query,
                statement.timeout_seconds * 1000,
                min(statement.max_rows, MAX_TASK_STATEMENT_ROWS),
            )
            try:
                for batch in batches:
                    if self.is_cancelled:
                        self._close()
                        return False
                    for row in batch:
                        sender.add([_to_text(value) for value in row])
                sender.flush()
            finally:
                batches.close()
        except Exception as error:
            if self.is_cancelled:
                self._close()
                return False
            duration = time.time() - start
            result = _error_result(error, duration)
            if getattr(session.conn, 'broken', False):
                result['error_kind'] = 'connection_error'
            if (
                not isinstance(
                    error,
                    (psycopg.errors.DatabaseError, StatementTimeoutError, RowTooLargeError, ChunkEmitError),
                )
                or isinstance(error, NoResultSetError)
                or result['error_kind'] == 'connection_error'
            ):
                self._close()
            self.log.warning(
                "Data Observability task %s statement %s failed (%.3fs): %s",
                self._task.task_id,
                statement.id,
                duration,
                error,
            )
            self.log.debug("Failed statement SQL: %s", statement.query)
        else:
            result = {
                'status': 'success',
                'duration_s': time.time() - start,
                'error': None,
                'error_kind': None,
                'error_code': None,
            }
        if not session.usable:
            self._close()
        self._emit_final(statement, sender, columns, result)
        return True

    def _base_event(self) -> dict[str, Any]:
        return {
            'timestamp': int(time.time() * 1000),
            'config_id': self._task.config_id,
            'task_id': self._task.task_id,
            'db_type': 'postgres',
            'db_host': self.reported_hostname,
            'db_port': self._config.port,
        }

    def _emit_final(
        self,
        statement: Statement,
        sender: _ChunkSender,
        columns: list[str],
        result: dict[str, Any],
    ) -> None:
        # Rows read but not yet sent when a read fails are discarded: the final event counts only
        # the chunks already sent.
        final = {
            **sender.routing,
            'timestamp': int(time.time() * 1000),
            'kind': 'final',
            'db_name': statement.dbname,
            'query': statement.query,
            'timeout_ms': statement.timeout_seconds * 1000,
            'chunk_count': sender.sent_chunks,
            'row_count': sender.sent_rows,
            'columns': columns if result['status'] == 'success' else [],
            **result,
        }
        self._count_statement(result)
        self._emit(final)

    def _emit(self, event: dict[str, Any] | bytes, statement_id: str | None = None) -> bool:
        """Send one event, or its serialized payload. Returns False, logged and counted, if it fails."""
        if isinstance(event, dict):
            statement_id = event.get('statement_id')
        try:
            payload = event if isinstance(event, bytes) else json.encode_bytes(event)
            self.event_platform_event(payload, EVENT_TRACK_TYPE)
        except Exception as error:
            self.log.exception(
                "Failed to emit Data Observability task %s result for statement %s",
                self._task.task_id,
                statement_id,
            )
            self._count('dd.postgres.do_task.emit_failures', [f'exc_class:{type(error).__name__}'])
            return False
        return True

    def _count_statement(self, result: dict[str, Any]) -> None:
        tags = [f"status:{result['status']}"]
        if result['status'] == 'error':
            tags.append(f"error_kind:{result['error_kind']}")
        self._count('dd.postgres.do_task.statements', tags)

    def _base_metric_tags(self) -> list[str]:
        if self._metric_tags is None:
            self._metric_tags = [tag for tag in self.tag_manager.get_tags() if not tag.startswith('dd.internal')] + [
                'db_type:postgres'
            ]
        return self._metric_tags

    def _count(self, name: str, tags: list[str]) -> None:
        # Internal metrics must never cost the task a statement or a result.
        try:
            self.count(
                name,
                1,
                tags=self._base_metric_tags() + tags,
                hostname=self.reported_hostname,
                raw=True,
            )
        except Exception:
            self.log.debug(
                "Failed to submit %s for Data Observability task %s", name, self._task.task_id, exc_info=True
            )


class _ChunkSender:
    """Collects one execution's rows and sends a chunk event each time they reach the budget."""

    def __init__(self, check: PostgresTaskCheck, statement: Statement, result_id: str) -> None:
        self._check = check
        self.routing = {**check._base_event(), 'statement_id': statement.id, 'result_id': result_id}
        envelope = {**self.routing, 'kind': 'chunk', 'chunk_index': MAX_TASK_STATEMENT_ROWS, 'rows': []}
        self._budget = MAX_EVENT_BYTES - len(json.encode_bytes(envelope))
        self._rows: list[bytes] = []
        self._size = 0
        self.sent_chunks = 0
        self.sent_rows = 0

    def add(self, row: list[str | None]) -> None:
        """Add one row, sending the pending rows first if it doesn't fit in their chunk."""
        encoded = json.encode_bytes(row)
        row_size = len(encoded) + 1
        if row_size > self._budget:
            raise RowTooLargeError(self.sent_rows + len(self._rows), len(encoded))
        if self._size + row_size > self._budget:
            self.flush()
        self._rows.append(encoded)
        self._size += row_size

    def flush(self) -> None:
        """Send the pending rows as a chunk event. Raises ChunkEmitError if it can't be sent."""
        if not self._rows:
            return
        envelope = json.encode_bytes(
            {**self.routing, 'timestamp': int(time.time() * 1000), 'kind': 'chunk', 'chunk_index': self.sent_chunks}
        )
        payload = b''.join((envelope[:-1], b',"rows":[', b','.join(self._rows), b']}'))
        if not self._check._emit(payload, self.routing['statement_id']):
            raise ChunkEmitError(self.sent_chunks)
        self.sent_chunks += 1
        self.sent_rows += len(self._rows)
        self._rows, self._size = [], 0


def _cancel_connection_quietly(conn: Any, log: Any) -> None:
    try:
        conn.cancel_safe(timeout=CANCEL_REQUEST_TIMEOUT_SECONDS)
    except Exception:
        log.debug("Failed to cancel Data Observability task query", exc_info=True)


def _close_quietly(conn: Any, log: Any) -> None:
    try:
        conn.close()
    except Exception:
        log.debug("Failed to close Data Observability task connection", exc_info=True)


def _error_result(error: Exception, duration: float, connecting: bool = False) -> dict[str, Any]:
    sqlstate = getattr(error, 'sqlstate', None)
    code = str(sqlstate) if sqlstate else None
    if isinstance(error, (RowTooLargeError, ChunkEmitError, StatementTimeoutError)):
        kind = error.error_kind
    elif (
        connecting
        or isinstance(error, psycopg.InterfaceError)
        or (code is not None and (code.startswith('08') or code in CONNECTION_ERROR_SQLSTATES))
    ):
        kind = 'connection_error'
    elif code == STATEMENT_TIMEOUT_SQLSTATE:
        kind = 'statement_timeout'
    elif code == LOCK_TIMEOUT_SQLSTATE:
        kind = 'lock_timeout'
    else:
        kind = 'sql_error'
    message = str(error)
    if connecting:
        message = f'Statement not executed: could not connect to the database: {error}'
    return {
        'status': 'error',
        'duration_s': duration,
        'error': message,
        'error_kind': kind,
        'error_code': code,
    }


def _to_text(value: Any) -> str | None:
    """
    Render a column value as text, the only type the backend accepts besides null. Statements cast
    their columns to text in SQL; this keeps a value they don't cast readable.
    """
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode('utf-8', errors='replace')
    return str(value)
