# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from binascii import hexlify
from collections.abc import Sequence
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

AGENT_EVENTS_QUERY = """/* DDIGNORE */
SELECT MEMBER, APPLICATION_HANDLE, UOW_ID, ACTIVITY_ID, EVENT_STATE, EVENT_TYPE, EVENT_OBJECT,
       EVENT_OBJECT_NAME, AGENT_STATE_LAST_UPDATE_TIME, CURRENT TIMESTAMP AS OBSERVED_TIMESTAMP
FROM TABLE(SYSPROC.MON_GET_AGENT(NULL, NULL, NULL, -1)) AS A
WHERE AGENT_TYPE = 'COORDINATOR' AND ACTIVITY_ID > 0
  AND APPLICATION_HANDLE <> SYSPROC.MON_GET_APPLICATION_HANDLE()
"""

LOCK_WAITS_QUERY = f"""/* DDIGNORE */
SELECT REQ_MEMBER, REQ_APPLICATION_HANDLE, REQ_EXECUTABLE_ID, HLD_MEMBER, HLD_APPLICATION_HANDLE,
       LOCK_NAME, LOCK_OBJECT_TYPE, LOCK_MODE_REQUESTED, LOCK_WAIT_START_TIME,
       CURRENT TIMESTAMP AS OBSERVED_TIMESTAMP
FROM TABLE(SYSPROC.MON_GET_APPL_LOCKWAIT(NULL, -1)) AS W
FETCH FIRST {LOCK_WAIT_MAX_ROWS + 1} ROWS ONLY
"""

IDLE_CONNECTIONS_QUERY = """/* DDIGNORE */
WITH REQUESTED(APPLICATION_HANDLE) AS (VALUES {keys})
SELECT C.MEMBER, C.APPLICATION_HANDLE, C.APPLICATION_ID AS APPL_ID, C.SESSION_AUTH_ID,
       C.APPLICATION_NAME, C.CLIENT_APPLNAME, C.CLIENT_HOSTNAME, C.CLIENT_WRKSTNNAME,
       C.CONNECTION_START_TIME, C.WORKLOAD_OCCURRENCE_STATE, C.UOW_START_TIME,
       C.LAST_REQUEST_TYPE, C.LAST_EXECUTABLE_ID
FROM REQUESTED AS R,
     TABLE(SYSPROC.MON_GET_CONNECTION(R.APPLICATION_HANDLE, -1, 0)) AS C
WHERE NOT EXISTS (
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


def read_activity(connection: Any) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Read local activities oldest first, bounding SQL transfer and releasing the statement on every exit.

    The extra database row detects the row cap. Limits bound returned data, not the monitoring
    function's internal scan; the statement timeout bounds each execution separately.
    """
    cursor = ibm_db.prepare(connection, ACTIVITY_QUERY, {ibm_db.SQL_ATTR_QUERY_TIMEOUT: ACTIVITY_QUERY_TIMEOUT})
    rows = []
    stats = {'row_limit': 0}
    try:
        ibm_db.execute(cursor)
        for index in range(ACTIVITY_MAX_ROWS + 1):
            row = ibm_db.fetch_assoc(cursor)
            if row is False:
                break
            if index == ACTIVITY_MAX_ROWS:
                stats['row_limit'] = 1
                break
            _limit_statement_text(row)
            rows.append(row)
    finally:
        ibm_db.free_stmt(cursor)
    return rows, stats


class ActivityWaitReader:
    """Read optional data with a separate retry window for each monitoring routine."""

    def __init__(self, check: 'IbmDb2Check') -> None:
        self._check = check
        self._retry_after: dict[str, float] = {}

    def _read(
        self, connection: Any, source: str, routine: str, query: str, params: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]]:
        if monotonic() < self._retry_after.get(routine, 0):
            return []
        try:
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
        except Db2ConnectionError:
            raise
        except Exception as error:
            # The driver raises plain Exception and can include connection or SQL details in its message.
            message = str(error)
            code = match[1] if (match := search(r'\bSQLCODE[=:]\s*(-?\d+)\b', message)) else 'unknown'
            state = match[1] if (match := search(r'\bSQLSTATE[=:]\s*([A-Z0-9]{5})\b', message)) else 'unknown'
            if state.startswith('08'):
                raise Db2ConnectionError(f'{routine} failed with SQLSTATE={state} SQLCODE={code}') from None
            self._check.count(
                'dd.ibm_db2.query_activity.error',
                1,
                **self._check.debug_stats_kwargs([f'source:{source}', f'sqlcode:{code}']),
            )
            if code in OPTIONAL_READ_SQLCODES:
                self._retry_after[routine] = monotonic() + OPTIONAL_READ_RETRY_SECONDS
                self._check.log.warning(
                    'Db2 query activity: %s failed with SQLCODE=%s; retrying in 5 minutes', routine, code
                )
            else:
                self._check.log.warning(
                    'Db2 query activity: %s failed with SQLCODE=%s SQLSTATE=%s', routine, code, state
                )
            return []

    @tracked_method(agent_check_getter=attrgetter('_check'), track_result_length=True)
    def read_agent_events(self, connection: Any) -> list[dict[str, Any]]:
        return self._read(connection, 'agent_events', 'MON_GET_AGENT', AGENT_EVENTS_QUERY)

    @tracked_method(agent_check_getter=attrgetter('_check'), track_result_length=True)
    def read_lock_waits(self, connection: Any) -> list[dict[str, Any]]:
        """Return one extra row so the collector can detect the lock-wait cap."""
        return self._read(connection, 'lock_waits', 'MON_GET_APPL_LOCKWAIT', LOCK_WAITS_QUERY)

    @tracked_method(agent_check_getter=attrgetter('_check'), track_result_length=True)
    def read_idle_blockers(self, connection: Any, handles: set[int]) -> list[dict[str, Any]]:
        if not handles:
            return []
        connections = self._read(
            connection,
            'idle_blockers',
            'MON_GET_CONNECTION',
            IDLE_CONNECTIONS_QUERY.format(keys=', '.join(['(CAST(? AS BIGINT))'] * len(handles))),
            tuple(sorted(handles)),
        )
        keys = sorted({(row['member'], row['last_executable_id']) for row in connections if row['last_executable_id']})
        if keys:
            statements = self._read(
                connection,
                'idle_blockers',
                'MON_GET_PKG_CACHE_STMT',
                IDLE_STATEMENTS_QUERY.format(
                    keys=', '.join(['(CAST(? AS INTEGER), CAST(? AS VARCHAR(32) FOR BIT DATA))'] * len(keys))
                ),
                tuple(value for key in keys for value in key),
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


def _wait_fields(
    row: dict[str, Any], agent: dict[str, Any] | None, lock_waits: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    result = {}
    if agent is not None:
        result.update((column, agent[column]) for column in EVENT_COLUMNS if agent.get(column) is not None)
        if agent.get('event_object') in NAMED_EVENT_OBJECTS and agent.get('event_object_name') is not None:
            result['event_object_name'] = agent['event_object_name']
        elapsed = _elapsed_ns(agent.get('agent_state_last_update_time'), agent.get('observed_timestamp'))
        if elapsed is not None:
            result['event_elapsed_ns'] = elapsed

    if not row.get('executable_id'):
        return result
    lock = None
    holders = set()
    for wait in lock_waits:
        name = wait.get('lock_name')
        wait_start = wait.get('lock_wait_start_time')
        if isinstance(wait_start, datetime) and wait_start < row['local_start_time']:
            continue
        if not name or (
            agent is not None and (agent.get('event_object') != 'LOCK' or name != agent.get('event_object_name'))
        ):
            continue
        if lock is None:
            lock = wait
        elif name != lock['lock_name']:
            # Without a matching coordinator event there is no way to select one of several locks.
            return result
        holder = wait.get('hld_application_handle')
        if holder and holder > 0 and wait.get('hld_member') == row['member']:
            holders.add(holder)
    if lock is not None:
        result.update((column, lock[column]) for column in LOCK_COLUMNS if lock.get(column) is not None)
        elapsed = _elapsed_ns(lock.get('lock_wait_start_time'), lock.get('observed_timestamp'))
        if elapsed is not None:
            result['lock_wait_elapsed_ns'] = elapsed
        result['blocking_application_handles'] = sorted(holders)
    return result


def normalize_activity(
    row: dict[str, Any],
    database: str,
    agent: dict[str, Any] | None = None,
    lock_waits: Sequence[dict[str, Any]] = (),
) -> dict[str, Any] | None:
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
        **_wait_fields(row, agent, lock_waits),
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
