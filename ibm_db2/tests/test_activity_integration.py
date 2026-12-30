# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import subprocess
from binascii import hexlify
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_hex
from typing import Any
from uuid import uuid4

import ibm_db
import pytest

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.utils.db.sql import compute_sql_signature
from datadog_checks.dev import WaitFor
from datadog_checks.ibm_db2 import IbmDb2Check, activity
from datadog_checks.ibm_db2.activity import ACTIVITY_MAX_TEXT_BYTES, ActivityWaitReader, read_activity
from datadog_checks.ibm_db2.connection import get_connection_data

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures('dd_environment')]
IDLE_BLOCKER_COMMENT = '/* IDLE_BLOCKER_E2E */'


def _execute(connection: Any, query: str) -> None:
    cursor = ibm_db.exec_immediate(connection, query)
    ibm_db.free_stmt(cursor)


def _application_handle(connection: Any) -> int:
    cursor = ibm_db.exec_immediate(connection, 'VALUES SYSPROC.MON_GET_APPLICATION_HANDLE()')
    try:
        return ibm_db.fetch_tuple(cursor)[0]
    finally:
        ibm_db.free_stmt(cursor)


@pytest.fixture
def locked_table(instance: dict) -> Iterator[tuple[str, Any, int, Callable[[], Any]]]:
    target, user, password = get_connection_data(
        instance['db'], instance['username'], instance['password'], instance['host'], instance['port'], None, None, None
    )

    def connect() -> Any:
        return ibm_db.connect(target, user, password, {ibm_db.ATTR_CASE: ibm_db.CASE_LOWER})

    table = f'DB2INST1.DBM_ACTIVITY_{uuid4().hex.upper()}'
    admin = connect()
    created = False
    try:
        _execute(admin, f'CREATE TABLE {table} (ID INTEGER NOT NULL PRIMARY KEY, VALUE VARCHAR(100))')
        created = True
        _execute(admin, f"INSERT INTO {table} VALUES (1, 'seed'), (2, 'seed')")
        holder = _application_handle(admin)
        ibm_db.autocommit(admin, ibm_db.SQL_AUTOCOMMIT_OFF)
        _execute(admin, f"UPDATE {table} SET VALUE='held' WHERE ID=1 {IDLE_BLOCKER_COMMENT}")

        yield table, admin, holder, connect
    finally:
        ibm_db.rollback(admin)
        ibm_db.autocommit(admin, ibm_db.SQL_AUTOCOMMIT_ON)
        if created:
            _execute(admin, f'DROP TABLE {table}')
        ibm_db.close(admin)


def _blocked_update(connect: Callable[[], Any], query: str) -> None:
    connection = connect()
    try:
        _execute(connection, query)
    finally:
        ibm_db.close(connection)


def test_activity_reader(instance: dict, locked_table: tuple[str, Any, int, Callable[[], Any]]):
    """Read concurrent and Agent-tagged executions, truncate UTF-8 SQL, and remove completed work."""
    table, admin, _, connect = locked_table
    observer = connect()
    try:
        queries = [f"UPDATE {table} SET VALUE='literal-{n}' WHERE ID=1" for n in range(5)]
        queries[2] = "/* service='datadog-agent' */ " + queries[2]
        queries[3] = '/* DDIGNORE */ ' + queries[3]
        queries[4] += ' /*' + 'é中' * ACTIVITY_MAX_TEXT_BYTES + '*/'
        with ThreadPoolExecutor(max_workers=5) as workers:
            futures = [workers.submit(_blocked_update, connect, query) for query in queries]
            try:

                def assert_active() -> None:
                    rows, stats = read_activity(observer)
                    matching = [row for row in rows if table in (row['stmt_text'] or '')]
                    short = [row for row in matching if row['stmt_text_bytes'] <= ACTIVITY_MAX_TEXT_BYTES]
                    assert {row['stmt_text'] for row in short} == set(queries[:4])
                    assert len({row['application_handle'] for row in matching}) == 5
                    long = [row for row in matching if row['stmt_text_bytes'] > ACTIVITY_MAX_TEXT_BYTES]
                    assert len(long) == 1
                    text = long[0]['stmt_text']
                    assert len(text.encode('utf-8')) <= ACTIVITY_MAX_TEXT_BYTES
                    assert text.rstrip() == queries[4].encode('utf-8')[:ACTIVITY_MAX_TEXT_BYTES].decode(
                        'utf-8', errors='ignore'
                    )
                    assert long[0]['stmt_text_bytes'] == len(queries[4].encode('utf-8'))
                    assert all(row['executable_id'] for row in matching)
                    assert all(row['observed_timestamp'] > row['local_start_time'] for row in matching)
                    assert all(row['session_auth_id'].strip() == instance['username'].upper() for row in matching)
                    assert stats == {'row_limit': 0}

                WaitFor(assert_active, attempts=40, wait=0.25)()
            finally:
                ibm_db.rollback(admin)
            for future in futures:
                future.result(timeout=30)
        rows, _ = read_activity(observer)
        assert not any(table in (row['stmt_text'] or '') for row in rows)
    finally:
        ibm_db.close(observer)


def test_wait_readers(
    instance: dict, locked_table: tuple[str, Any, int, Callable[[], Any]], monkeypatch: pytest.MonkeyPatch
):
    """Match real waiters to their holder independently of the coordinator event."""
    table, admin, holder, connect = locked_table
    observer = connect()
    reader = ActivityWaitReader(IbmDb2Check('ibm_db2', {}, [instance]), lambda: None)
    query = f"UPDATE {table} SET VALUE='waiting' WHERE ID=1"
    other_query = f"UPDATE {table} SET VALUE='other' WHERE ID=1"
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            future = workers.submit(_blocked_update, connect, query)
            other = workers.submit(_blocked_update, connect, other_query)
            try:

                def assert_wait() -> None:
                    activities, stats = reader.read(observer)
                    waiters = [row for row in activities if row['stmt_text'] in {query, other_query}]
                    assert len(waiters) == 2
                    assert stats['lock_waits'] >= 2
                    for row in waiters:
                        assert row['event_type'] == 'ACQUIRE' and row['event_object'] == 'LOCK'
                        assert row['event_object_name'] == row['lock_name']
                        assert row['blocking_handles'] == str(holder)
                    handle = waiters[0]['application_handle']
                    idle = reader.read_idle_blockers(observer, {holder, handle}, waiters[0]['observed_timestamp'])
                    assert [row['application_handle'] for row in idle] == [holder]
                    assert idle[0]['workload_occurrence_state'] == 'UOWWAIT'
                    resolves_to_update = (idle[0].get('stmt_text') or '').startswith(f'UPDATE {table} ')
                    assert resolves_to_update
                    before_connection = idle[0]['connection_start_time'] - timedelta(microseconds=1)
                    assert not reader.read_idle_blockers(observer, {holder}, before_connection)

                WaitFor(assert_wait, attempts=40, wait=0.25)()
                agent_source = 'TABLE(SYSPROC.MON_GET_AGENT(NULL, NULL, NULL, -1))'
                query_without_coordinator_lock = activity.ACTIVITY_WITH_WAITS_QUERY.replace(
                    agent_source,
                    f"""(
                        SELECT MEMBER, APPLICATION_HANDLE, UOW_ID, ACTIVITY_ID, AGENT_TYPE, EVENT_STATE,
                               EVENT_TYPE, 'REQUEST' AS EVENT_OBJECT, EVENT_OBJECT_NAME,
                               AGENT_STATE_LAST_UPDATE_TIME
                        FROM {agent_source} AS COORDINATORS
                    )""",
                )
                monkeypatch.setattr(activity, 'ACTIVITY_WITH_WAITS_QUERY', query_without_coordinator_lock)
                rows, _ = reader.read(observer)
                waiters = [row for row in rows if row['stmt_text'] in {query, other_query}]
                assert len(waiters) == 2
                assert all(
                    row['event_object'] == 'REQUEST' and row['blocking_handles'] == str(holder) for row in waiters
                )
            finally:
                ibm_db.rollback(admin)
            future.result(timeout=30)
            other.result(timeout=30)
    finally:
        ibm_db.close(observer)


@pytest.mark.parametrize(
    'extra_start, extra_lock, activity_cap, lock_cap, expected',
    [
        (None, ('LOCK_A', '00:00:01'), 1000, 1000, '51,52'),
        ('00:00:02', None, 1000, 1000, '51'),
        ('00:00:00', None, 1000, 1000, None),
        (None, ('LOCK_B', '00:00:01'), 1000, 1000, None),
        ('00:00:02', ('LOCK_B', '00:00:03'), 1000, 1000, None),
        ('00:00:02', ('LOCK_A', '00:00:03'), 1000, 1000, None),
        ('00:00:02', None, 1, 1000, None),
        (None, ('LOCK_A', '00:00:01'), 1000, 1, None),
    ],
)
def test_joined_lock_attribution(
    instance: dict,
    locked_table: tuple[str, Any, int, Callable[[], Any]],
    monkeypatch: pytest.MonkeyPatch,
    extra_start: str | None,
    extra_lock: tuple[str, str] | None,
    activity_cap: int,
    lock_cap: int,
    expected: str | None,
):
    """Only complete, unique execution and lock matches can name holders."""
    _, _, _, connect = locked_table
    activity_rows = "(1, '00:00:00')"
    if extra_start is not None:
        activity_rows += f", (2, '{extra_start}')"
    lock_rows = "('LOCK_A', 51, '00:00:01')"
    if extra_lock is not None:
        name, wait_start = extra_lock
        lock_rows += f", ('{name}', 52, '{wait_start}')"

    query = (
        activity.ACTIVITY_WITH_WAITS_QUERY.replace(
            activity.ACTIVITY_QUERY,
            f"""
            SELECT 0 AS MEMBER, BIGINT(4242) AS APPLICATION_HANDLE, 1 AS UOW_ID,
                   ACTIVITY_ID, CAST(X'01' AS VARCHAR(32) FOR BIT DATA) AS EXECUTABLE_ID,
                   TIMESTAMP('2026-12-15 ' || START_TIME) AS LOCAL_START_TIME,
                   TIMESTAMP('2026-12-15 00:00:03') AS OBSERVED_TIMESTAMP, 'SELECT 1' AS STMT_TEXT
            FROM (VALUES {activity_rows}) AS A(ACTIVITY_ID, START_TIME)
            """,
        )
        .replace(
            'TABLE(SYSPROC.MON_GET_APPL_LOCKWAIT(NULL, -1)) AS W',
            f"""(
                SELECT 0 AS REQ_MEMBER, BIGINT(4242) AS REQ_APPLICATION_HANDLE,
                       CAST(X'01' AS VARCHAR(32) FOR BIT DATA) AS REQ_EXECUTABLE_ID,
                       0 AS HLD_MEMBER, HOLDER AS HLD_APPLICATION_HANDLE, NAME AS LOCK_NAME,
                       'ROW' AS LOCK_OBJECT_TYPE, 'X' AS LOCK_MODE_REQUESTED,
                       TIMESTAMP('2026-12-15 ' || WAIT_START) AS LOCK_WAIT_START_TIME
                FROM (VALUES {lock_rows}) AS L(NAME, HOLDER, WAIT_START)
            ) AS W""",
        )
        .replace('FROM SAMPLED_ACTIVITY) <= 1000', f'FROM SAMPLED_ACTIVITY) <= {activity_cap}')
        .replace('N.LOCK_WAIT_COUNT <= 1000', f'N.LOCK_WAIT_COUNT <= {lock_cap}')
    )
    monkeypatch.setattr(activity, 'ACTIVITY_WITH_WAITS_QUERY', query)
    connection = connect()
    try:
        reader = ActivityWaitReader(IbmDb2Check('ibm_db2', {}, [instance]), lambda: None)
        rows, _ = reader.read(connection)
        assert len(rows) == (2 if extra_start is not None else 1)
        first_row = next(row for row in rows if row['activity_id'] == 1)
        handles = first_row['blocking_handles']
        assert (sorted(handles.split(',')) if handles else None) == (expected.split(',') if expected else None)
        assert first_row['lock_name'] == ('LOCK_A' if expected else None)
        for row in rows:
            if row['activity_id'] == 2:
                assert row['lock_name'] is None
                assert row['blocking_handles'] is None
    finally:
        ibm_db.close(connection)


@pytest.fixture
def collect_activity(aggregator: AggregatorStub, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable]:
    # These integration tests exercise real monitoring reads. The packaged-Agent test exercises native obfuscation.
    monkeypatch.setattr(
        'datadog_checks.base.utils.db.query_metrics.obfuscation.obfuscate_sql_with_metadata',
        lambda *_: {'query': 'UPDATE DBM_ACTIVITY SET VALUE = ? WHERE ID = ?', 'metadata': {}},
    )
    jobs = {}

    def collect(instance: dict) -> list[dict]:
        key = instance['username']
        if key not in jobs:
            config = {**instance, 'dbm': True, 'query_activity': {'enabled': True}, 'query_metrics': {'enabled': False}}
            jobs[key] = IbmDb2Check('ibm_db2', {}, [config])._query_samples
        aggregator.reset()
        jobs[key].run_job()
        events = aggregator.get_event_platform_events('dbm-activity')
        assert len(events) == 1
        return events[0]['ibm_db2_activity']

    try:
        yield collect
    finally:
        for job in jobs.values():
            job.shutdown()


def test_query_activity_blocking_chain(
    instance: dict,
    locked_table: tuple[str, Any, int, Callable[[], Any]],
    collect_activity: Callable[[dict], list[dict]],
):
    """Keep the middle session in-flight while the root holder appears once as an idle row."""
    table, admin, root_handle, connect = locked_table
    middle, tail = connect(), connect()
    try:
        middle_handle, tail_handle = _application_handle(middle), _application_handle(tail)
        ibm_db.autocommit(middle, ibm_db.SQL_AUTOCOMMIT_OFF)
        _execute(middle, f"UPDATE {table} SET VALUE='middle' WHERE ID=2")
        with ThreadPoolExecutor(max_workers=2) as workers:
            blocked_middle = workers.submit(_execute, middle, f"UPDATE {table} SET VALUE='waiting' WHERE ID=1")
            blocked_tail = workers.submit(_execute, tail, f"UPDATE {table} SET VALUE='waiting' WHERE ID=2")
            try:

                def assert_chain() -> None:
                    rows = collect_activity(instance)
                    (root,) = [row for row in rows if row['application_handle'] == root_handle]
                    (middle_row,) = [row for row in rows if row['application_handle'] == middle_handle]
                    (tail_row,) = [row for row in rows if row['application_handle'] == tail_handle]
                    assert root['workload_occurrence_state'] == 'UOWWAIT'
                    assert 'activity_id' not in root
                    assert 'blocking_application_handles' not in root
                    assert middle_row['blocking_application_handles'] == [root_handle]
                    assert tail_row['blocking_application_handles'] == [middle_handle]
                    assert rows.index(root) > max(rows.index(middle_row), rows.index(tail_row))

                WaitFor(assert_chain, attempts=40, wait=0.25)()
            finally:
                ibm_db.rollback(admin)
                try:
                    blocked_middle.result(timeout=30)
                finally:
                    ibm_db.rollback(middle)
            blocked_tail.result(timeout=30)
    finally:
        ibm_db.close(middle)
        ibm_db.close(tail)


@pytest.mark.parametrize('first_grant', ['MON_GET_AGENT', 'MON_GET_APPL_LOCKWAIT'])
def test_query_activity_restricted_user(
    instance: dict,
    locked_table: tuple[str, Any, int, Callable[[], Any]],
    collect_activity: Callable[[dict], list[dict]],
    monkeypatch: pytest.MonkeyPatch,
    first_grant: str,
):
    """Either missing grant preserves base activity until both grants are available."""
    table, admin, holder, connect = locked_table
    user = f'ddwait{uuid4().hex[:10]}'
    password = token_hex(20)
    restricted = {**instance, 'username': user, 'password': password}
    owner, waiter = connect(), connect()
    now = 1000
    monkeypatch.setattr(activity, 'monotonic', lambda: now)
    try:
        subprocess.run(['docker', 'exec', 'ibm_db2', 'useradd', '-M', user], check=True, capture_output=True)
    except BaseException:
        ibm_db.close(owner)
        ibm_db.close(waiter)
        raise
    try:
        subprocess.run(
            ['docker', 'exec', '-i', 'ibm_db2', 'chpasswd'],
            input=f'{user}:{password}\n',
            text=True,
            check=True,
            capture_output=True,
        )
        _execute(owner, f'GRANT CONNECT ON DATABASE TO USER {user}')
        for routine in ('MON_GET_ACTIVITY', 'MON_GET_CONNECTION', 'MON_GET_APPLICATION_HANDLE'):
            _execute(owner, f'GRANT EXECUTE ON FUNCTION SYSPROC.{routine} TO USER {user}')
        _execute(owner, f'GRANT EXECUTE ON FUNCTION SYSPROC.{first_grant} TO USER {user}')
        waiter_handle = _application_handle(waiter)
        query = f"UPDATE {table} SET VALUE='waiting' WHERE ID=1"
        with ThreadPoolExecutor(max_workers=1) as workers:
            pending = workers.submit(_execute, waiter, query)
            try:

                def sample_waiter() -> tuple[dict, list[dict]]:
                    rows = collect_activity(restricted)
                    matching = [row for row in rows if row['application_handle'] == waiter_handle]
                    assert len(matching) == 1
                    return matching[0], rows

                def assert_waiter_active() -> None:
                    sample_waiter()

                WaitFor(assert_waiter_active, attempts=40, wait=0.25)()
                row, rows = sample_waiter()
                assert not {'event_object', 'lock_name', 'blocking_application_handles'} & row.keys()
                assert not any(row['application_handle'] == holder for row in rows)
                second_grant = 'MON_GET_AGENT' if first_grant == 'MON_GET_APPL_LOCKWAIT' else 'MON_GET_APPL_LOCKWAIT'
                _execute(owner, f'GRANT EXECUTE ON FUNCTION SYSPROC.{second_grant} TO USER {user}')
                now += activity.OPTIONAL_READ_RETRY_SECONDS
                row, rows = sample_waiter()
                assert row['event_type'] == 'ACQUIRE'
                assert row['event_object'] == 'LOCK'
                assert row['blocking_application_handles'] == [holder]
                (idle,) = [row for row in rows if row['application_handle'] == holder]
                assert idle['workload_occurrence_state'] == 'UOWWAIT'
                assert 'statement' not in idle
            finally:
                ibm_db.rollback(admin)
            pending.result(timeout=30)
    finally:
        ibm_db.close(owner)
        ibm_db.close(waiter)
        subprocess.run(['docker', 'exec', 'ibm_db2', 'userdel', user], check=True, capture_output=True)


@pytest.mark.e2e
def test_query_activity_e2e(
    dd_agent_check: Callable[..., AggregatorStub],
    instance: dict,
    locked_table: tuple[str, Any, int, Callable[[], Any]],
):
    """The packaged Agent samples a locked query with real obfuscation, comments, timing, and executable identity."""
    table, admin, holder, connect = locked_table
    query = f"/* ACTIVITY_E2E */ UPDATE {table} SET VALUE='literal' WHERE ID=1"
    observer = connect()
    reader = ActivityWaitReader(IbmDb2Check('ibm_db2', {}, [instance]), lambda: None)
    expected = {}
    try:
        with ThreadPoolExecutor(max_workers=1) as workers:
            future = workers.submit(_blocked_update, connect, query)
            try:

                def assert_active() -> None:
                    rows, _ = reader.read(observer)
                    matching = [row for row in rows if row['stmt_text'] == query]
                    assert len(matching) == 1
                    assert matching[0]['blocking_handles'] == str(holder)
                    expected.update(matching[0])

                WaitFor(assert_active, attempts=40, wait=0.25)()
                instance.update(dbm=True, query_activity={'enabled': True}, query_metrics={'enabled': False})
                aggregator = dd_agent_check(instance, env_vars={'DBM_THREADED_JOB_RUN_SYNC': 'true'})
                events = aggregator.get_event_platform_events('dbm-activity')
                assert len(events) == 1
                signature = compute_sql_signature(f'UPDATE {table} SET VALUE = ? WHERE ID = ?')
                matching = [
                    row
                    for row in events[0]['ibm_db2_activity']
                    if row['application_handle'] == expected['application_handle']
                ]
                assert len(matching) == 1
                row = matching[0]
                assert row['query_signature'] == signature
                assert row['elapsed_ns'] > 0
                assert row['executable_id'] == hexlify(expected['executable_id']).decode('ascii')
                assert row['dd_comments'] == ['/* ACTIVITY_E2E */']
                assert row['query_truncated'] == 'not_truncated'
                assert row['event_type'] == 'ACQUIRE'
                assert row['event_object'] == 'LOCK'
                assert row['event_object_name'] == row['lock_name']
                assert row['lock_object_type'] == 'ROW'
                assert row['lock_mode_requested']
                assert row['lock_wait_elapsed_ns'] > 0
                assert row['blocking_application_handles'] == [holder]
                (idle,) = [row for row in events[0]['ibm_db2_activity'] if row['application_handle'] == holder]
                assert idle['workload_occurrence_state'] == 'UOWWAIT'
                assert idle['statement'] == f'UPDATE {table} SET VALUE = ? WHERE ID = ?'
                assert idle['dd_comments'] == [IDLE_BLOCKER_COMMENT]
                assert 'activity_id' not in idle
            finally:
                ibm_db.rollback(admin)
            future.result(timeout=30)
        aggregator.reset()
        dd_agent_check(instance, env_vars={'DBM_THREADED_JOB_RUN_SYNC': 'true'})
        events = aggregator.get_event_platform_events('dbm-activity')
        assert len(events) == 1
        for row in events[0]['ibm_db2_activity']:
            assert row['application_handle'] != holder
            assert row.get('query_signature') != signature
    finally:
        ibm_db.close(observer)
