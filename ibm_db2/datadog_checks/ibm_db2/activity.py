# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from binascii import hexlify
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from operator import attrgetter
from re import search
from time import monotonic
from typing import TYPE_CHECKING, Any

import ibm_db

from datadog_checks.base.utils.db.query_metrics import obfuscate_statement
from datadog_checks.base.utils.tracking import tracked_method

from .connection import Db2ConnectionError
from .utils import OBFUSCATION_OPTIONS

if TYPE_CHECKING:
    from .ibm_db2 import IbmDb2Check

IDENTITY_COLUMNS = ('member', 'application_handle', 'appl_id', 'uow_id', 'activity_id')
CONTEXT_COLUMNS = (
    'activity_state',
    'session_auth_id',
    'application_name',
    'client_applname',
    'client_hostname',
    'client_wrkstnname',
)
EVENT_COLUMNS = ('event_state', 'event_type', 'event_object')
NAMED_EVENT_OBJECTS = frozenset({'LOCK', 'WLM_QUEUE', 'LATCH', 'TQ_SEND', 'TQ_RECEIVE'})
LOCK_COLUMNS = ('lock_name', 'lock_object_type', 'lock_mode_requested')
IDLE_IDENTITY_COLUMNS = ('member', 'application_handle', 'appl_id')
IDLE_CONTEXT_COLUMNS = (*CONTEXT_COLUMNS[1:], 'workload_occurrence_state', 'last_request_type')
CONTEXT_MAX_CHARS = 512
ACTIVITY_MAX_ROWS = 1_000
ACTIVITY_MAX_TEXT_BYTES = 16_384
ACTIVITY_QUERY_TIMEOUT = 5
LOCK_WAIT_MAX_ROWS = 1_000
OPTIONAL_READ_RETRY_SECONDS = 300
OPTIONAL_READ_TIMEOUT_RETRY_SECONDS = 30
OPTIONAL_READ_SQLCODES = frozenset({'-551', '-440', '-206'})

ACTIVITY_QUERY = f"""/* DDIGNORE */
SELECT A.MEMBER, A.APPLICATION_HANDLE, A.APPL_ID, A.UOW_ID, A.ACTIVITY_ID,
       A.EXECUTABLE_ID, A.PLANID,
       A.LOCAL_START_TIME, CURRENT TIMESTAMP AS OBSERVED_TIMESTAMP, A.ACTIVITY_STATE,
       OCTET_LENGTH(A.STMT_TEXT) AS STMT_TEXT_BYTES,
       CAST(SUBSTRING(A.STMT_TEXT, 1, LEAST(OCTET_LENGTH(A.STMT_TEXT), {ACTIVITY_MAX_TEXT_BYTES}), OCTETS)
            AS VARCHAR({ACTIVITY_MAX_TEXT_BYTES} OCTETS)) AS STMT_TEXT,
       C.SESSION_AUTH_ID, C.APPLICATION_NAME, C.CLIENT_APPLNAME, C.CLIENT_HOSTNAME,
       C.CLIENT_WRKSTNNAME, C.CONNECTION_START_TIME
FROM TABLE(SYSPROC.MON_GET_ACTIVITY(NULL, -1)) AS A
LEFT JOIN TABLE(SYSPROC.MON_GET_CONNECTION(NULL, -1, 0)) AS C
  ON A.MEMBER = C.MEMBER AND A.APPLICATION_HANDLE = C.APPLICATION_HANDLE
WHERE A.APPLICATION_HANDLE <> SYSPROC.MON_GET_APPLICATION_HANDLE()
ORDER BY A.LOCAL_START_TIME, A.MEMBER, A.APPLICATION_HANDLE, A.UOW_ID, A.ACTIVITY_ID
FETCH FIRST {ACTIVITY_MAX_ROWS + 1} ROWS ONLY
"""

# Aggregate holders before returning activity so a lock with several holders consumes only one activity row.
ACTIVITY_WITH_WAITS_QUERY = f"""/* DDIGNORE */
WITH SAMPLED_ACTIVITY AS (
    {ACTIVITY_QUERY}
),
LOCK_WAITS AS (
    SELECT REQ_MEMBER, REQ_APPLICATION_HANDLE, REQ_EXECUTABLE_ID, HLD_MEMBER, HLD_APPLICATION_HANDLE,
           LOCK_NAME, LOCK_OBJECT_TYPE, LOCK_MODE_REQUESTED, LOCK_WAIT_START_TIME,
           ROW_NUMBER() OVER () AS WAIT_ROW
    FROM TABLE(SYSPROC.MON_GET_APPL_LOCKWAIT(NULL, -1)) AS W
    FETCH FIRST {LOCK_WAIT_MAX_ROWS + 1} ROWS ONLY
),
LOCK_WAIT_TOTAL AS (
    SELECT COUNT(*) AS LOCK_WAIT_COUNT FROM LOCK_WAITS
),
MATCHED_WAITS AS (
    SELECT A.MEMBER, A.APPLICATION_HANDLE, A.UOW_ID, A.ACTIVITY_ID,
           W.LOCK_NAME, W.LOCK_OBJECT_TYPE, W.LOCK_MODE_REQUESTED, W.LOCK_WAIT_START_TIME,
           W.HLD_MEMBER, W.HLD_APPLICATION_HANDLE,
           COUNT(*) OVER (PARTITION BY W.WAIT_ROW) AS ACTIVITY_MATCHES
    FROM LOCK_WAITS AS W
    JOIN SAMPLED_ACTIVITY AS A
      ON W.REQ_MEMBER = A.MEMBER AND W.REQ_APPLICATION_HANDLE = A.APPLICATION_HANDLE
      AND W.REQ_EXECUTABLE_ID = A.EXECUTABLE_ID
      AND W.LOCK_WAIT_START_TIME BETWEEN A.LOCAL_START_TIME AND A.OBSERVED_TIMESTAMP
    CROSS JOIN LOCK_WAIT_TOTAL AS N
    WHERE W.LOCK_NAME <> '' AND N.LOCK_WAIT_COUNT <= {LOCK_WAIT_MAX_ROWS}
      AND (SELECT COUNT(*) FROM SAMPLED_ACTIVITY) <= {ACTIVITY_MAX_ROWS}
),
ACTIVITY_LOCKS AS (
    SELECT MEMBER, APPLICATION_HANDLE, UOW_ID, ACTIVITY_ID,
           MIN(LOCK_NAME) AS LOCK_NAME, MIN(LOCK_OBJECT_TYPE) AS LOCK_OBJECT_TYPE,
           MIN(LOCK_MODE_REQUESTED) AS LOCK_MODE_REQUESTED,
           MIN(LOCK_WAIT_START_TIME) AS LOCK_WAIT_START_TIME,
           LISTAGG(CAST(CASE WHEN HLD_MEMBER = MEMBER AND HLD_APPLICATION_HANDLE > 0
                       THEN HLD_APPLICATION_HANDLE END AS VARCHAR(32000)), ',') AS BLOCKING_HANDLES
    FROM MATCHED_WAITS
    GROUP BY MEMBER, APPLICATION_HANDLE, UOW_ID, ACTIVITY_ID
    HAVING MAX(ACTIVITY_MATCHES) = 1 AND COUNT(DISTINCT LOCK_NAME) = 1
)
SELECT A.*, G.EVENT_STATE, G.EVENT_TYPE, G.EVENT_OBJECT, G.EVENT_OBJECT_NAME,
       G.AGENT_STATE_LAST_UPDATE_TIME,
       L.LOCK_NAME, L.LOCK_OBJECT_TYPE, L.LOCK_MODE_REQUESTED, L.LOCK_WAIT_START_TIME,
       L.BLOCKING_HANDLES, N.LOCK_WAIT_COUNT
FROM SAMPLED_ACTIVITY AS A
CROSS JOIN LOCK_WAIT_TOTAL AS N
LEFT JOIN TABLE(SYSPROC.MON_GET_AGENT(NULL, NULL, NULL, -1)) AS G
    ON G.AGENT_TYPE = 'COORDINATOR' AND G.MEMBER = A.MEMBER
    AND G.APPLICATION_HANDLE = A.APPLICATION_HANDLE AND G.UOW_ID = A.UOW_ID
    AND G.ACTIVITY_ID = A.ACTIVITY_ID AND G.ACTIVITY_ID > 0
LEFT JOIN ACTIVITY_LOCKS AS L
    ON L.MEMBER = A.MEMBER AND L.APPLICATION_HANDLE = A.APPLICATION_HANDLE
    AND L.UOW_ID = A.UOW_ID AND L.ACTIVITY_ID = A.ACTIVITY_ID
ORDER BY A.LOCAL_START_TIME, A.MEMBER, A.APPLICATION_HANDLE, A.UOW_ID, A.ACTIVITY_ID
"""

IDLE_CONNECTIONS_QUERY = """/* DDIGNORE */
WITH REQUESTED(APPLICATION_HANDLE) AS (VALUES {keys})
SELECT C.MEMBER, C.APPLICATION_HANDLE, C.APPLICATION_ID AS APPL_ID, C.SESSION_AUTH_ID,
       C.APPLICATION_NAME, C.CLIENT_APPLNAME, C.CLIENT_HOSTNAME, C.CLIENT_WRKSTNNAME,
       C.CONNECTION_START_TIME, C.WORKLOAD_OCCURRENCE_STATE, C.UOW_START_TIME,
       C.LAST_REQUEST_TYPE, C.LAST_EXECUTABLE_ID
FROM REQUESTED AS R,
     TABLE(SYSPROC.MON_GET_CONNECTION(R.APPLICATION_HANDLE, -1, 0)) AS C
WHERE C.CONNECTION_START_TIME <= CAST(? AS TIMESTAMP)
  AND NOT EXISTS (
    SELECT 1 FROM TABLE(SYSPROC.MON_GET_ACTIVITY(C.APPLICATION_HANDLE, C.MEMBER)) AS A
)
"""

IDLE_STATEMENTS_QUERY = f"""/* DDIGNORE */
WITH REQUESTED(MEMBER, EXECUTABLE_ID) AS (VALUES {{keys}})
SELECT S.MEMBER, S.EXECUTABLE_ID, OCTET_LENGTH(S.STMT_TEXT) AS STMT_TEXT_BYTES,
       CAST(SUBSTRING(S.STMT_TEXT, 1, LEAST(OCTET_LENGTH(S.STMT_TEXT), {ACTIVITY_MAX_TEXT_BYTES}), OCTETS)
            AS VARCHAR({ACTIVITY_MAX_TEXT_BYTES} OCTETS)) AS STMT_TEXT
FROM REQUESTED AS R,
     TABLE(SYSPROC.MON_GET_PKG_CACHE_STMT(NULL, R.EXECUTABLE_ID, NULL, R.MEMBER)) AS S
"""


def _limit_statement_text(row: dict[str, Any]) -> None:
    if row['stmt_text']:
        text = row['stmt_text'].encode('utf-8')
        if len(text) > ACTIVITY_MAX_TEXT_BYTES:
            # Preserve evidence of truncation in either the database code page or UTF-8.
            row['stmt_text_bytes'] = max(row['stmt_text_bytes'], len(text))
            row['stmt_text'] = text[:ACTIVITY_MAX_TEXT_BYTES].decode('utf-8', errors='ignore')


def _fetch_rows(connection: Any, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    cursor = ibm_db.prepare(connection, query, {ibm_db.SQL_ATTR_QUERY_TIMEOUT: ACTIVITY_QUERY_TIMEOUT})
    try:
        if params:
            ibm_db.execute(cursor, params)
        else:
            ibm_db.execute(cursor)
        rows = []
        while (row := ibm_db.fetch_assoc(cursor)) is not False:
            rows.append(row)
        return rows
    finally:
        ibm_db.free_stmt(cursor)


def _activity_snapshot(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    stats = {'row_limit': int(len(rows) > ACTIVITY_MAX_ROWS)}
    rows = rows[:ACTIVITY_MAX_ROWS]
    for row in rows:
        _limit_statement_text(row)
    return rows, stats


def read_activity(connection: Any) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Read the base snapshot with the existing activity grants."""
    return _activity_snapshot(_fetch_rows(connection, ACTIVITY_QUERY))


class ActivityWaitReader:
    """Use the enriched snapshot when available and preserve base activity on setup errors."""

    def __init__(self, check: 'IbmDb2Check', raise_if_cancelled: Callable[[], None]) -> None:
        self._check = check
        self._raise_if_cancelled = raise_if_cancelled
        self._retry_after: dict[str, float] = {}

    def _read(
        self, connection: Any, source: str, query: str, params: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]] | None:
        self._raise_if_cancelled()
        if monotonic() < self._retry_after.get(source, 0):
            return None
        try:
            return _fetch_rows(connection, query, params)
        except Db2ConnectionError:
            raise
        except Exception as error:
            # The driver raises plain Exception and can include connection or SQL details in its message.
            message = str(error)
            code = match[1] if (match := search(r'\bSQLCODE[=:]\s*(-?\d+)\b', message)) else 'unknown'
            state = match[1] if (match := search(r'\bSQLSTATE[=:]\s*([A-Z0-9]{5})\b', message)) else 'unknown'
            disconnected = state.startswith('08')
            if code == '-1224' and state == '55032':
                # SQL1224N can also interrupt a request without ending the connection.
                self._raise_if_cancelled()
                disconnected = not ibm_db.active(connection)
            if disconnected:
                raise Db2ConnectionError(f'{source} failed with SQLSTATE={state} SQLCODE={code}') from None
            self._check.count(
                'dd.ibm_db2.query_activity.error',
                1,
                **self._check.debug_stats_kwargs([f'source:{source}', f'sqlcode:{code}']),
            )
            if code == '-952' and state == '57014':
                self._raise_if_cancelled()
                self._retry_after[source] = monotonic() + OPTIONAL_READ_TIMEOUT_RETRY_SECONDS
                self._check.log.warning(
                    'Db2 query activity: %s interrupted with SQLCODE=%s; retrying in %s seconds',
                    source,
                    code,
                    OPTIONAL_READ_TIMEOUT_RETRY_SECONDS,
                )
            elif code in OPTIONAL_READ_SQLCODES:
                self._retry_after[source] = monotonic() + OPTIONAL_READ_RETRY_SECONDS
                if source == 'waits_and_blockers' and code == '-551':
                    self._check.log.warning(
                        'Db2 waits and blockers are disabled (SQLCODE=%s). Grant EXECUTE on '
                        'SYSPROC.MON_GET_AGENT and SYSPROC.MON_GET_APPL_LOCKWAIT to the Datadog database user. '
                        'The Agent will retry after 5 minutes.',
                        code,
                    )
                else:
                    self._check.log.warning(
                        'Db2 query activity: %s failed with SQLCODE=%s; retrying in 5 minutes', source, code
                    )
            else:
                self._check.log.warning(
                    'Db2 query activity: %s failed with SQLCODE=%s SQLSTATE=%s', source, code, state
                )
            return None

    @tracked_method(agent_check_getter=attrgetter('_check'))
    def read(self, connection: Any) -> tuple[list[dict[str, Any]], dict[str, int]]:
        rows = self._read(connection, 'waits_and_blockers', ACTIVITY_WITH_WAITS_QUERY)
        if rows is None:
            self._raise_if_cancelled()
            return read_activity(connection)
        lock_waits = rows[0]['lock_wait_count'] if rows else 0
        rows, stats = _activity_snapshot(rows)
        stats.update(
            lock_waits=min(lock_waits, LOCK_WAIT_MAX_ROWS), lock_wait_row_limit=int(lock_waits > LOCK_WAIT_MAX_ROWS)
        )
        return rows, stats

    @tracked_method(agent_check_getter=attrgetter('_check'), track_result_length=True)
    def read_idle_blockers(
        self, connection: Any, handles: set[int], observed_timestamp: datetime
    ) -> list[dict[str, Any]]:
        """Fetch idle holders that were connected at the snapshot time."""
        if not handles:
            return []
        connections = (
            self._read(
                connection,
                'idle_connections',
                IDLE_CONNECTIONS_QUERY.format(keys=', '.join(['(CAST(? AS BIGINT))'] * len(handles))),
                (*sorted(handles), observed_timestamp),
            )
            or []
        )
        keys = sorted({(row['member'], row['last_executable_id']) for row in connections if row['last_executable_id']})
        if keys:
            statements = (
                self._read(
                    connection,
                    'idle_statement_text',
                    IDLE_STATEMENTS_QUERY.format(
                        keys=', '.join(['(CAST(? AS INTEGER), CAST(? AS VARCHAR(32) FOR BIT DATA))'] * len(keys))
                    ),
                    tuple(value for key in keys for value in key),
                )
                or []
            )
            for row in statements:
                _limit_statement_text(row)
            by_key = {(row['member'], row['executable_id']): row for row in statements}
            for row in connections:
                cached = by_key.get((row['member'], row['last_executable_id']))
                if cached is not None:
                    row['stmt_text'] = cached['stmt_text']
                    row['stmt_text_bytes'] = cached['stmt_text_bytes']
        return connections


def _elapsed_ns(start: Any, observed: Any) -> int | None:
    if isinstance(start, datetime) and isinstance(observed, datetime) and observed >= start:
        return (observed - start) // timedelta(microseconds=1) * 1_000
    return None


def _statement_fields(row: dict[str, Any]) -> dict[str, Any]:
    raw_text = row.get('stmt_text')
    if not isinstance(raw_text, str) or not raw_text.strip():
        return {}
    statement = obfuscate_statement(raw_text, OBFUSCATION_OPTIONS)
    if statement is None or not statement.obfuscated_query:
        return {}
    return {
        'statement': statement.obfuscated_query,
        'query_signature': statement.query_signature,
        'dd_tables': statement.tables,
        'dd_commands': statement.commands,
        'dd_comments': statement.comments,
        'query_truncated': 'truncated'
        if (row.get('stmt_text_bytes') or 0) > ACTIVITY_MAX_TEXT_BYTES
        else 'not_truncated',
    }


def _context_fields(row: dict[str, Any], columns: Sequence[str]) -> dict[str, Any]:
    result = {}
    for column in columns:
        value = row.get(column)
        if isinstance(value, str) and value.strip():
            result[column] = value.strip()[:CONTEXT_MAX_CHARS]
    if isinstance(connection_start := row.get('connection_start_time'), datetime):
        result['connection_start_time'] = connection_start.isoformat()
    return result


def _wait_fields(row: dict[str, Any], start: datetime, observed: datetime) -> dict[str, Any]:
    result = {column: row[column] for column in EVENT_COLUMNS if row.get(column) is not None}
    if row.get('event_object') in NAMED_EVENT_OBJECTS and row.get('event_object_name') is not None:
        result['event_object_name'] = row['event_object_name']
    if (elapsed := _elapsed_ns(row.get('agent_state_last_update_time'), observed)) is not None:
        result['event_elapsed_ns'] = elapsed
    wait_start = row.get('lock_wait_start_time')
    if row.get('lock_name') is not None and isinstance(wait_start, datetime) and start <= wait_start <= observed:
        result.update((column, row[column]) for column in LOCK_COLUMNS if row.get(column) is not None)
        result['lock_wait_elapsed_ns'] = _elapsed_ns(wait_start, observed)
        handles = row.get('blocking_handles')
        result['blocking_application_handles'] = (
            sorted({int(handle) for handle in handles.split(',')}) if handles else []
        )
    return result


def normalize_activity(row: dict[str, Any], database: str) -> dict[str, Any] | None:
    """Build an allowlisted observation; both timestamps must come from the database's local clock.

    Connection context is optional and never contributes to execution identity: the monitoring
    join may lose that context while an activity remains visible. SQL is obfuscated and its
    extracted metadata is preserved. Unavailable SQL, timestamps, or identity omit the sample.
    """
    start, observed = row.get('local_start_time'), row.get('observed_timestamp')
    if any(row.get(column) is None for column in IDENTITY_COLUMNS):
        return None
    elapsed = _elapsed_ns(start, observed)
    if elapsed is None:
        return None
    statement = _statement_fields(row)
    if not statement:
        return None

    result = {
        **statement,
        'database_name': database,
        'elapsed_ns': elapsed,
        'local_start_time': start.isoformat(),
        **{column: row[column] for column in IDENTITY_COLUMNS},
        **_context_fields(row, CONTEXT_COLUMNS),
        **_wait_fields(row, start, observed),
    }
    if row.get('executable_id') is not None:
        result['executable_id'] = hexlify(row['executable_id']).decode('ascii')
    if row.get('planid') is not None:
        result['planid'] = row['planid']
    return result


def normalize_idle_blocker(row: dict[str, Any], database: str) -> dict[str, Any] | None:
    """Keep the holder's connection row even if its last statement cannot be sampled."""
    if any(row.get(column) is None for column in IDLE_IDENTITY_COLUMNS):
        return None
    result = {
        **_statement_fields(row),
        'database_name': database,
        **{column: row[column] for column in IDLE_IDENTITY_COLUMNS},
        **_context_fields(row, IDLE_CONTEXT_COLUMNS),
    }
    if isinstance(uow_start := row.get('uow_start_time'), datetime):
        result['uow_start_time'] = uow_start.isoformat()
    return result
