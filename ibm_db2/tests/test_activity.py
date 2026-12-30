# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.ibm_db2 import IbmDb2Check, activity, query_samples
from datadog_checks.ibm_db2.activity import IDENTITY_COLUMNS, normalize_activity, normalize_idle_blocker

pytestmark = pytest.mark.unit


@pytest.fixture
def activity_row() -> dict:
    return {
        'member': 0,
        'application_handle': 41,
        'appl_id': '127.0.0.1.1234.261117000000',
        'uow_id': 2,
        'activity_id': 1,
        'executable_id': b'\x00\xab\xff',
        'planid': 42,
        'local_start_time': datetime(2026, 11, 17, 23, 59, 59, 987654),
        'observed_timestamp': datetime(2026, 11, 19, 0, 0, 1, 123456),
        'stmt_text': "SELECT TABNAME FROM SYSCAT.TABLES WHERE TABSCHEMA = 'LITERAL_SECRET' /* COMMENT_SECRET */",
        'activity_state': '  EXECUTING  ',
        'session_auth_id': '  DB2APP  ',
        'client_hostname': 'client.example',
        'connection_start_time': datetime(2026, 11, 17, 23),
        'eff_stmt_text': 'RAW_SECRET',
    }


@pytest.fixture(autouse=True)
def obfuscator(monkeypatch: pytest.MonkeyPatch):
    # This is the response shape from the native Agent obfuscator, which the Python stub cannot run.
    monkeypatch.setattr(
        'datadog_checks.base.utils.db.query_metrics.obfuscation.obfuscate_sql_with_metadata',
        lambda *_args: {
            'query': 'SELECT TABNAME FROM SYSCAT.TABLES WHERE TABSCHEMA = ?',
            'metadata': {'tables': ['SYSCAT.TABLES'], 'commands': ['SELECT'], 'comments': ['COMMENT_SECRET']},
        },
    )


def test_activity_observation(activity_row: dict):
    """Preserve execution context, extracted comments, and elapsed time without forwarding raw SQL."""
    result = normalize_activity(activity_row, 'orders')
    assert result['elapsed_ns'] == 86_401_135_802_000
    assert result['local_start_time'] == '2026-11-17T23:59:59.987654'
    assert {key: result[key] for key in IDENTITY_COLUMNS} == {
        'member': 0,
        'application_handle': 41,
        'appl_id': '127.0.0.1.1234.261117000000',
        'uow_id': 2,
        'activity_id': 1,
    }
    assert result['session_auth_id'] == 'DB2APP'
    assert result['activity_state'] == 'EXECUTING'
    assert result['client_hostname'] == 'client.example'
    assert result['database_name'] == 'orders'
    assert result['dd_tables'] == ['SYSCAT.TABLES']
    assert result['dd_commands'] == ['SELECT']
    assert result['dd_comments'] == ['COMMENT_SECRET']
    assert result['query_truncated'] == 'not_truncated'
    assert result['executable_id'] == '00abff'
    assert result['planid'] == 42
    assert result['statement'] == 'SELECT TABNAME FROM SYSCAT.TABLES WHERE TABSCHEMA = ?'
    assert result['query_signature'] == '90a75242b2190030'
    assert 'LITERAL_SECRET' not in json.dumps(result)
    assert 'RAW_SECRET' not in json.dumps(result)
    assert 'eff_stmt_text' not in result


@pytest.mark.parametrize('text_bytes, expected', [(16_384, 'not_truncated'), (16_385, 'truncated')])
def test_activity_truncation(activity_row: dict, text_bytes: int, expected: str):
    """Identify incomplete SQL from the reader's original byte count, including the exact limit."""
    result = normalize_activity({**activity_row, 'stmt_text_bytes': text_bytes}, 'orders')
    assert result['query_truncated'] == expected


@pytest.mark.parametrize('missing', [None, 'absent'])
def test_activity_optional_identifiers(activity_row: dict, missing: str | None):
    """Unavailable package-cache identity must not discard an otherwise usable activity observation."""
    for key in ('executable_id', 'planid'):
        if missing is None:
            activity_row[key] = None
        else:
            activity_row.pop(key)
    result = normalize_activity(activity_row, 'orders')
    assert result is not None
    assert not {'executable_id', 'planid'} & result.keys()


def test_activity_elapsed_survives_missing_context(activity_row: dict):
    """Elapsed time advances even if the optional connection join disappears between observations."""
    first = normalize_activity(activity_row, 'orders')
    later = {**activity_row, 'observed_timestamp': activity_row['observed_timestamp'] + timedelta(seconds=2)}
    for key in ('session_auth_id', 'client_hostname', 'connection_start_time'):
        later.pop(key)
    second = normalize_activity(later, 'orders')
    assert second['elapsed_ns'] == first['elapsed_ns'] + 2_000_000_000
    assert not {'session_auth_id', 'client_hostname', 'connection_start_time'} & second.keys()


@pytest.mark.parametrize(
    'patch',
    [
        {'stmt_text': None},
        {'stmt_text': '  '},
        {'local_start_time': None},
        {'observed_timestamp': None},
        {'observed_timestamp': datetime(2026, 1, 1)},
        {'application_handle': None},
    ],
)
def test_unusable_observation(activity_row: dict, patch: dict):
    """Unavailable text or identity and invalid time must not fabricate a usable sample."""
    assert normalize_activity({**activity_row, **patch}, 'orders') is None


def test_obfuscation_failure(activity_row: dict, monkeypatch: pytest.MonkeyPatch):
    """An obfuscator failure must omit the sample instead of sending the original statement."""

    def fail(*_args: object) -> None:
        raise ValueError('Could not obfuscate')

    monkeypatch.setattr('datadog_checks.base.utils.db.query_metrics.obfuscation.obfuscate_sql_with_metadata', fail)
    assert normalize_activity(activity_row, 'orders') is None


@pytest.mark.parametrize('handles, expected', [('52,51,52', [51, 52]), (None, [])])
def test_normalize_lock_wait(activity_row: dict, handles: str | None, expected: list[int]):
    """Preserve the joined lock fields and emit each returned holder once."""
    observed = activity_row['observed_timestamp']
    row = {
        **activity_row,
        'event_state': 'IDLE',
        'event_type': 'ACQUIRE',
        'event_object': 'LOCK',
        'event_object_name': 'LOCK_A',
        'event_object_details': 'FREE_TEXT',
        'agent_state_last_update_time': observed - timedelta(seconds=1),
        'lock_name': 'LOCK_A',
        'lock_object_type': 'ROW',
        'lock_mode_requested': 'U',
        'lock_wait_start_time': observed - timedelta(seconds=2),
        'blocking_handles': handles,
    }
    result = normalize_activity(row, 'orders')
    assert result is not None
    assert result['event_state'] == 'IDLE'
    assert result['event_type'] == 'ACQUIRE'
    assert result['event_object'] == 'LOCK'
    assert result['event_object_name'] == result['lock_name'] == 'LOCK_A'
    assert result['event_elapsed_ns'] == 1_000_000_000
    assert result['lock_wait_elapsed_ns'] == 2_000_000_000
    assert result['lock_object_type'] == 'ROW'
    assert result['lock_mode_requested'] == 'U'
    assert result['blocking_application_handles'] == expected
    assert 'FREE_TEXT' not in json.dumps(result)


@pytest.mark.parametrize(
    'timestamp, offset_us, has_lock',
    [
        ('local_start_time', -1, False),
        ('local_start_time', 0, True),
        ('observed_timestamp', 0, True),
        ('observed_timestamp', 1, False),
        (None, 0, False),
    ],
)
def test_normalize_lock_wait_execution_window(
    activity_row: dict, timestamp: str | None, offset_us: int, has_lock: bool
):
    wait_start = activity_row[timestamp] + timedelta(microseconds=offset_us) if timestamp else None
    row = {
        **activity_row,
        'event_type': 'PROCESS',
        'event_object': 'REQUEST',
        'lock_name': 'LOCK_A',
        'lock_object_type': 'ROW',
        'lock_mode_requested': 'U',
        'lock_wait_start_time': wait_start,
        'blocking_handles': '52',
    }
    result = normalize_activity(row, 'orders')
    assert result is not None
    assert result['event_type'] == 'PROCESS'
    assert result['event_object'] == 'REQUEST'
    if has_lock:
        assert result['lock_name'] == 'LOCK_A'
        assert result['blocking_application_handles'] == [52]
    else:
        assert (
            not {
                'lock_name',
                'lock_object_type',
                'lock_mode_requested',
                'lock_wait_elapsed_ns',
                'blocking_application_handles',
            }
            & result.keys()
        )


def test_normalize_agent_event(activity_row: dict):
    """A processing agent omits undocumented names and negative elapsed values."""
    row = {
        **activity_row,
        'event_type': 'PROCESS',
        'event_object': 'REQUEST',
        'event_object_name': 'LOCK_A',
        'agent_state_last_update_time': activity_row['observed_timestamp'] + timedelta(seconds=1),
    }
    result = normalize_activity(row, 'orders')
    assert result is not None
    assert result['event_type'] == 'PROCESS'
    assert not {'event_object_name', 'event_elapsed_ns', 'lock_name', 'blocking_application_handles'} & result.keys()


@pytest.mark.parametrize('has_text', [True, False])
def test_normalize_idle_blocker(activity_row: dict, has_text: bool):
    """Keep the idle holder's context and include standard metadata when its statement is cached."""
    row = {
        **activity_row,
        'stmt_text': activity_row['stmt_text'] if has_text else None,
        'workload_occurrence_state': ' UOWWAIT ',
        'last_request_type': 'EXECUTE',
        'uow_start_time': activity_row['local_start_time'],
    }
    result = normalize_idle_blocker(row, 'orders')
    assert result is not None
    assert result['application_handle'] == activity_row['application_handle']
    assert result['session_auth_id'] == 'DB2APP'
    assert result['workload_occurrence_state'] == 'UOWWAIT'
    assert result['last_request_type'] == 'EXECUTE'
    assert result['uow_start_time'] == '2026-11-17T23:59:59.987654'
    assert not {'uow_id', 'activity_id', 'activity_state', 'local_start_time', 'elapsed_ns'} & result.keys()
    if has_text:
        assert result['statement'] == 'SELECT TABNAME FROM SYSCAT.TABLES WHERE TABSCHEMA = ?'
        assert result['dd_comments'] == ['COMMENT_SECRET']
        assert 'LITERAL_SECRET' not in json.dumps(result)
    else:
        assert not {'statement', 'query_signature', 'dd_tables', 'dd_commands', 'dd_comments'} & result.keys()


@pytest.mark.parametrize('count, expected_limit', [(1, 0), (3, 1)])
def test_activity_reader_limits(monkeypatch: pytest.MonkeyPatch, count: int, expected_limit: int):
    """Return an oldest-first prefix and report whether the extra fetched row exceeded the cap."""
    monkeypatch.setattr(activity, 'ACTIVITY_MAX_ROWS', 2)
    rows = [{'stmt_text': str(index)} for index in range(count)]
    cursor = object()
    prepare, release = Mock(return_value=cursor), Mock()
    monkeypatch.setattr(activity.ibm_db, 'prepare', prepare)
    monkeypatch.setattr(activity.ibm_db, 'execute', Mock())
    monkeypatch.setattr(activity.ibm_db, 'fetch_assoc', Mock(side_effect=[*rows, False]))
    monkeypatch.setattr(activity.ibm_db, 'free_stmt', release)
    result, stats = activity.read_activity('connection')
    assert result == rows[:2]
    assert stats == {'row_limit': expected_limit}
    prepare.assert_called_once_with(
        'connection', activity.ACTIVITY_QUERY, {activity.ibm_db.SQL_ATTR_QUERY_TIMEOUT: activity.ACTIVITY_QUERY_TIMEOUT}
    )
    release.assert_called_once_with(cursor)


@pytest.mark.parametrize(
    'text, database_bytes, expected_text, truncated',
    [
        ('SELECT 1', 8, 'SELECT 1', 'not_truncated'),
        ('é' * 8192, 8192, 'é' * 8192, 'not_truncated'),
        ('é' * 10000, 10000, 'é' * 8192, 'truncated'),
        ('中' * 6000, 12000, '中' * 5461, 'truncated'),
        ('é' * 10000, 50000, 'é' * 8192, 'truncated'),
        ('A' * 16384, 50000, 'A' * 16384, 'truncated'),
        (None, None, None, None),
    ],
)
def test_activity_reader_utf8_limit(
    monkeypatch: pytest.MonkeyPatch,
    activity_row: dict,
    text: str | None,
    database_bytes: int | None,
    expected_text: str | None,
    truncated: str | None,
):
    """Code-page expansion must not exceed the UTF-8 cap or hide either source of truncation."""
    row = {**activity_row, 'stmt_text': text, 'stmt_text_bytes': database_bytes}
    monkeypatch.setattr(activity.ibm_db, 'prepare', Mock())
    monkeypatch.setattr(activity.ibm_db, 'execute', Mock())
    monkeypatch.setattr(activity.ibm_db, 'fetch_assoc', Mock(side_effect=[row, False]))
    monkeypatch.setattr(activity.ibm_db, 'free_stmt', Mock())
    rows, _ = activity.read_activity('connection')
    assert len(rows) == 1
    assert rows[0]['stmt_text'] == expected_text
    result = normalize_activity(rows[0], 'orders')
    if truncated is None:
        assert result is None
    else:
        assert result['query_truncated'] == truncated


def test_wait_reader_cools_down_after_query_timeout(
    instance: dict, activity_row: dict, monkeypatch: pytest.MonkeyPatch
):
    """A timed-out enrichment read preserves base activity until the retry window opens."""
    from datadog_checks.ibm_db2 import IbmDb2Check

    reader = activity.ActivityWaitReader(IbmDb2Check('ibm_db2', {}, [instance]), lambda: None)
    connection = object()
    clock = Mock(return_value=1000)
    enriched = {**activity_row, 'lock_wait_count': 1, 'lock_name': 'LOCK_A'}

    def fetch(_connection: object, query: str, _params: tuple[object, ...] = ()) -> list[dict]:
        if query == activity.ACTIVITY_QUERY:
            return [activity_row]
        if clock.return_value == 1000:
            raise RuntimeError('SQLSTATE=57014 SQLCODE=-952')
        return [enriched]

    monkeypatch.setattr(activity, 'monotonic', clock)
    monkeypatch.setattr(activity, '_fetch_rows', fetch)
    assert reader.read(connection)[0] == [activity_row]
    clock.return_value = 1029
    assert reader.read(connection)[0] == [activity_row]
    clock.return_value = 1030
    assert reader.read(connection)[0] == [enriched]


@pytest.mark.parametrize('stage', ['execute', 'fetch_assoc'])
def test_activity_reader_failure_releases_statement(monkeypatch: pytest.MonkeyPatch, stage: str):
    """A failed monitoring read must propagate its error and release the native statement, never return idle data."""
    cursor = object()
    monkeypatch.setattr(activity.ibm_db, 'prepare', Mock(return_value=cursor))
    monkeypatch.setattr(activity.ibm_db, 'execute', Mock())
    monkeypatch.setattr(activity.ibm_db, 'fetch_assoc', Mock())
    monkeypatch.setattr(activity.ibm_db, stage, Mock(side_effect=RuntimeError('SQLSTATE=HYT00')))
    release = Mock()
    monkeypatch.setattr(activity.ibm_db, 'free_stmt', release)
    with pytest.raises(RuntimeError, match='SQLSTATE=HYT00'):
        activity.read_activity('connection')
    release.assert_called_once_with(cursor)


@pytest.mark.parametrize('dbm, enabled', [(False, False), (False, True), (True, False), (True, True)])
def test_query_activity_registration(
    instance: dict,
    aggregator: AggregatorStub,
    monkeypatch: pytest.MonkeyPatch,
    activity_row: dict,
    dbm: bool,
    enabled: bool,
):
    """Only explicit DBM sampling submits activity with configured tags in the common envelope."""
    monkeypatch.setenv('DBM_THREADED_JOB_RUN_SYNC', 'true')
    instance.update(
        dbm=dbm,
        query_metrics={'enabled': False},
        query_activity={'enabled': enabled},
        collect_schemas={'enabled': False},
        service='orders',
    )
    instance['tags'] = ['custom_tag:query-activity']
    check = IbmDb2Check('ibm_db2', {}, [instance])
    source = Mock(return_value=([activity_row], {'row_limit': 0}))
    monkeypatch.setattr(activity.ActivityWaitReader, 'read', source)
    if dbm:
        monkeypatch.setattr(check._query_samples._connection, 'ensure_connected', Mock())
    check.run_async_jobs(check.tags)
    events = aggregator.get_event_platform_events('dbm-activity')
    assert len(events) == source.call_count == int(dbm and enabled)
    if events:
        event = events[0]
        assert event['ddsource'] == 'ibm_db2'
        assert event['dbm_type'] == 'activity'
        assert event['service'] == 'orders'
        assert 'custom_tag:query-activity' in event['ddtags']
        assert event['host'] == check.reported_hostname
        assert event['database_instance'] == check.database_identifier
        assert event['collection_interval'] == 10
        assert event['ibm_db2_activity'][0]['database_name'] == instance['db']
        assert 'LITERAL_SECRET' not in json.dumps(event)
        assert 'RAW_SECRET' not in json.dumps(event)
        assert event['ibm_db2_activity'][0]['dd_comments'] == ['COMMENT_SECRET']
        owned_handle = object()
        check._query_samples._connection.conn = owned_handle
        with pytest.MonkeyPatch.context() as patch:
            close = Mock()
            patch.setattr(activity.ibm_db, 'close', close)
            check.cancel()
            close.assert_called_once_with(owned_handle)


@pytest.mark.parametrize('serializer_name', ['stdlib', 'meteorjson'])
@pytest.mark.parametrize('multibyte', [False, True])
def test_query_activity_payload_cap(
    instance: dict,
    aggregator: AggregatorStub,
    monkeypatch: pytest.MonkeyPatch,
    activity_row: dict,
    serializer_name: str,
    multibyte: bool,
):
    """Cap serialized bytes, including multibyte context, while retaining the oldest-first prefix."""
    serializer = json if serializer_name == 'stdlib' else pytest.importorskip('meteorjson')
    monkeypatch.setattr(query_samples, 'json', serializer)
    if multibyte:
        activity_row.update(client_applname='表' * 512, client_wrkstnname='表' * 512)
    instance.update(dbm=True, query_activity={'enabled': True})
    check = IbmDb2Check('ibm_db2', {}, [instance])
    collector = check._query_samples
    monkeypatch.setattr(collector._connection, 'ensure_connected', Mock())
    rows = [activity_row, {**activity_row, 'application_handle': 42}]
    monkeypatch.setattr(collector._wait_reader, 'read', lambda _connection: (rows, {'row_limit': 0}))
    collector.run_job()
    event = aggregator.get_event_platform_events('dbm-activity')[0]
    assert len(event['ibm_db2_activity']) == 2
    one_row = {**event, 'ibm_db2_activity': event['ibm_db2_activity'][:1]}
    encoded = serializer.dumps(one_row)
    limit = len(encoded.encode('utf-8') if isinstance(encoded, str) else encoded) + 16
    if multibyte:
        assert len(str(event)) < limit
    monkeypatch.setattr(query_samples, 'ACTIVITY_PAYLOAD_MAX_BYTES', limit)
    aggregator.reset()
    collector.run_job()
    capped = aggregator.get_event_platform_events('dbm-activity')[0]
    encoded = aggregator.get_event_platform_events('dbm-activity', parse_json=False)[0]
    assert len(encoded.encode('utf-8') if isinstance(encoded, str) else encoded) <= limit
    assert [row['application_handle'] for row in capped['ibm_db2_activity']] == [activity_row['application_handle']]
    aggregator.assert_metric('dd.ibm_db2.query_activity.payload_limit', value=1)


@pytest.fixture
def activity_job(instance: dict, monkeypatch: pytest.MonkeyPatch) -> query_samples.QuerySamplesCollector:
    instance.update(dbm=True, query_activity={'enabled': True})
    collector = IbmDb2Check('ibm_db2', {}, [instance])._query_samples
    monkeypatch.setattr(collector._connection, 'ensure_connected', Mock())
    return collector


def test_query_activity_drops_idle_blocker_before_activity(
    activity_job: query_samples.QuerySamplesCollector,
    activity_row: dict,
    aggregator: AggregatorStub,
    monkeypatch: pytest.MonkeyPatch,
):
    """Preserve in-flight rows and same-snapshot references when idle rows exceed the byte limit."""
    active = [
        {
            **activity_row,
            'lock_name': 'LOCK_A',
            'lock_wait_start_time': activity_row['local_start_time'],
            'blocking_handles': '52',
        },
        {**activity_row, 'application_handle': 53},
    ]
    monkeypatch.setattr(activity_job._wait_reader, 'read', lambda _: (active, {'row_limit': 0}))
    idle = {**activity_row, 'application_handle': 52, 'workload_occurrence_state': 'UOWWAIT'}
    monkeypatch.setattr(activity_job._wait_reader, 'read_idle_blockers', Mock(return_value=[idle]))
    activity_job.run_job()
    event = aggregator.get_event_platform_events('dbm-activity')[0]
    assert [row['application_handle'] for row in event['ibm_db2_activity']] == [41, 53, 52]
    assert event['ibm_db2_activity'][0]['blocking_application_handles'] == [52]
    event['ibm_db2_activity'].pop()
    monkeypatch.setattr(query_samples, 'ACTIVITY_PAYLOAD_MAX_BYTES', query_samples._json_size(event) + 32)
    aggregator.reset()
    activity_job.run_job()
    rows = aggregator.get_event_platform_events('dbm-activity')[0]['ibm_db2_activity']
    assert [row['application_handle'] for row in rows] == [41, 53]
    assert rows[0]['blocking_application_handles'] == []
    aggregator.assert_metric('dd.ibm_db2.query_activity.payload_limit', value=1)


@pytest.mark.parametrize('sqlcode', [-551, -440, -206])
def test_query_activity_enrichment_backoff(
    activity_job: query_samples.QuerySamplesCollector,
    activity_row: dict,
    aggregator: AggregatorStub,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    sqlcode: int,
):
    """Failed enrichment preserves base activity until the joined query succeeds on retry."""
    clock = Mock()
    enriched = {
        **activity_row,
        'event_object': 'LOCK',
        'lock_name': 'LOCK_A',
        'lock_wait_start_time': activity_row['local_start_time'],
        'lock_wait_count': 1,
    }

    def prepare(_conn: object, query: str, _options: dict) -> object:
        if query == activity.ACTIVITY_QUERY:
            return iter([activity_row])
        if clock.return_value == 1000:
            raise RuntimeError(f'SQLCODE={sqlcode} PRIVATE_DRIVER_MESSAGE')
        return iter([enriched])

    monkeypatch.setattr(activity, 'monotonic', clock)
    monkeypatch.setattr(activity.ibm_db, 'prepare', prepare)
    monkeypatch.setattr(activity.ibm_db, 'execute', Mock())
    monkeypatch.setattr(activity.ibm_db, 'fetch_assoc', lambda cursor: next(cursor, False))
    monkeypatch.setattr(activity.ibm_db, 'free_stmt', Mock())
    for now in (1000, 1299, 1300):
        clock.return_value = now
        activity_job.run_job()
    assert caplog.text.count(f'SQLCODE={sqlcode}') == 1
    if sqlcode == -551:
        assert 'Db2 waits and blockers are disabled' in caplog.text
        assert 'Grant EXECUTE on SYSPROC.MON_GET_AGENT and SYSPROC.MON_GET_APPL_LOCKWAIT' in caplog.text
    assert 'PRIVATE_DRIVER_MESSAGE' not in caplog.text
    events = aggregator.get_event_platform_events('dbm-activity')
    assert len(events) == 3
    for index, event in enumerate(events):
        (row,) = event['ibm_db2_activity']
        assert row['application_handle'] == 41
        assert ('event_object' in row) == ('lock_name' in row) == (index == 2)
    assert not aggregator.get_event_platform_events('dbm-health')


@pytest.mark.parametrize('phase', ['base_activity', 'idle_statement_text'])
def test_query_activity_starts_no_further_read_on_cancel(
    activity_job: query_samples.QuerySamplesCollector, activity_row: dict, monkeypatch: pytest.MonkeyPatch, phase: str
):
    """Cancellation during an earlier read prevents the fallback or package-cache read from starting."""

    def first_read(*_args: object) -> list[dict]:
        activity_job.cancel()
        if phase == 'base_activity':
            raise RuntimeError('SQLCODE=-551')
        return [{'member': 0, 'last_executable_id': b'executable'}]

    fetch = Mock(side_effect=first_read)
    monkeypatch.setattr(activity, '_fetch_rows', fetch)
    with pytest.raises(RuntimeError, match='Db2 activity collection cancelled'):
        if phase == 'base_activity':
            activity_job._wait_reader.read('connection')
        else:
            activity_job._wait_reader.read_idle_blockers('connection', {41}, activity_row['observed_timestamp'])
    assert fetch.call_count == 1


def test_query_activity_failed_read_is_not_idle(
    instance: dict, aggregator: AggregatorStub, monkeypatch: pytest.MonkeyPatch
):
    """A failed read produces no snapshot, while a subsequent successful idle read emits an empty observation."""
    instance.update(dbm=True, query_activity={'enabled': True})
    check = IbmDb2Check('ibm_db2', {}, [instance])
    collector = check._query_samples
    monkeypatch.setattr(collector._connection, 'ensure_connected', Mock())
    source = Mock(side_effect=[RuntimeError('SQLSTATE=HYT00'), ([], {'row_limit': 0})])
    monkeypatch.setattr(collector._wait_reader, 'read', source)
    with pytest.raises(RuntimeError, match='SQLSTATE=HYT00'):
        collector.run_job()
    assert not aggregator.get_event_platform_events('dbm-activity')
    collector.run_job()
    assert aggregator.get_event_platform_events('dbm-activity')[0]['ibm_db2_activity'] == []


def test_wait_reader_preserves_activity_after_interrupted_request(
    instance: dict, activity_row: dict, monkeypatch: pytest.MonkeyPatch
):
    """A request-level SQL1224N on a live connection still allows base activity collection."""
    reader = activity.ActivityWaitReader(IbmDb2Check('ibm_db2', {}, [instance]), lambda: None)
    fetch = Mock(side_effect=[RuntimeError('SQLSTATE=55032 SQLCODE=-1224'), [activity_row]])
    monkeypatch.setattr(activity, '_fetch_rows', fetch)
    monkeypatch.setattr(activity.ibm_db, 'active', Mock(return_value=True))
    rows, _ = reader.read(object())
    assert rows == [activity_row]


@pytest.mark.parametrize(
    'failure_stage, sqlstate', [('connect', '08006'), ('activity', '42501'), ('waits', '08006'), ('idle', '55032')]
)
def test_query_activity_error_health(
    instance: dict,
    activity_row: dict,
    aggregator: AggregatorStub,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
    sqlstate: str,
):
    """Connection and read failures report sanitized feature health without fabricating an idle snapshot."""
    from datadog_checks.ibm_db2.connection import Db2ConnectionError

    monkeypatch.delenv('DBM_THREADED_JOB_RUN_SYNC', raising=False)
    instance.update(dbm=True, query_activity={'enabled': True})
    check = IbmDb2Check('ibm_db2', {}, [instance])
    collector = check._query_samples
    error = Exception(f'SECRET SQLSTATE={sqlstate}')
    connect = Mock(side_effect=Db2ConnectionError(str(error)) if failure_stage == 'connect' else None)
    monkeypatch.setattr(collector._connection, 'ensure_connected', connect)
    if failure_stage == 'activity':
        monkeypatch.setattr(collector._wait_reader, 'read', Mock(side_effect=error))
    elif failure_stage == 'waits':
        monkeypatch.setattr(activity, '_fetch_rows', Mock(side_effect=[error, [activity_row]]))
    elif failure_stage == 'idle':
        enriched = {
            **activity_row,
            'lock_name': 'LOCK_A',
            'lock_wait_start_time': activity_row['local_start_time'],
            'blocking_handles': '52',
            'lock_wait_count': 1,
        }
        error = Exception(f'{error} SQLCODE=-1224')
        monkeypatch.setattr(activity, '_fetch_rows', Mock(side_effect=[[enriched], error]))
        monkeypatch.setattr(activity.ibm_db, 'active', Mock(return_value=False))
    collector.run_job_loop(check.tags)
    collector.wait_for_completion()
    health = [event for event in aggregator.get_event_platform_events('dbm-health') if event['name'] == 'unknown_error']
    assert len(health) == 1
    assert health[0]['data']['job_name'] == 'query-activity'
    assert health[0]['data']['sqlstate'] == sqlstate
    assert 'SECRET' not in json.dumps(health)
    assert not aggregator.get_event_platform_events('dbm-activity')
    check.cancel()
