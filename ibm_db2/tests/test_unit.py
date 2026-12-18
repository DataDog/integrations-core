# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json as stdlib_json
from collections.abc import Iterator
from datetime import datetime
from threading import Event

import ibm_db
import mock
import pytest
from cachetools import TTLCache

from datadog_checks.base import ConfigurationError
from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.utils.db.health import HealthEvent, HealthStatus
from datadog_checks.base.utils.db.query_metrics import ObfuscationResult
from datadog_checks.ibm_db2 import IbmDb2Check, queries, query_metrics
from datadog_checks.ibm_db2.connection import Db2Connection, Db2ConnectionError, get_connection_data

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    'config, expected',
    [
        ({}, ['db2.example.com', 'db2.example.com']),
        ({'database_identifier': None}, ['db2.example.com', 'db2.example.com']),
        ({'database_identifier': {}}, ['db2.example.com', 'db2.example.com']),
        (
            {'database_identifier': {'template': '$resolved_hostname:$port'}},
            ['db2.example.com:50000', 'db2.example.com:50001'],
        ),
        (
            {'database_identifier': {'template': '$team-$host:$port'}},
            ['test-db2.internal:50000', 'test-db2.internal:50001'],
        ),
    ],
)
def test_database_identifier_payloads(
    instance: dict, aggregator: AggregatorStub, monkeypatch: pytest.MonkeyPatch, config: dict, expected: list[str]
):
    """Templates distinguish colocated instances across metrics and DBM streams; defaults retain hostname identity."""
    instance.update(dbm=True, host='db2.internal', tags=['team:test'], **config)
    monkeypatch.setattr('datadog_checks.ibm_db2.ibm_db2.agent_host_resolver', lambda host: 'db2.example.com')
    checks = [IbmDb2Check('ibm_db2', {}, [{**instance, 'port': port}]) for port in (50000, 50001)]
    counters = ('count', 'time', 'cpu_time', 'rows_read', 'rows_returned', 'lock_wait_time', 'lock_waits')
    inserted = datetime(2026, 1, 1)
    key = (0, '01', inserted)
    for check in checks:
        with mock.patch.object(check._connection, 'iter_rows', return_value=[{'total_connections': 1}]):
            check._metrics.query_instance()
        check._send_database_instance_metadata()
        snapshots = [
            {'member': 0, 'executable_id': b'\x01', 'insert_timestamp': inserted, **dict.fromkeys(counters, count)}
            for count in (1, 2)
        ]
        with (
            mock.patch.object(check._query_metrics._connection, 'ensure_connected'),
            mock.patch('ibm_db.prepare'),
            mock.patch('ibm_db.execute'),
            mock.patch('ibm_db.free_stmt'),
            mock.patch('ibm_db.fetch_assoc', side_effect=[snapshots[0], False, snapshots[1], False]),
            mock.patch.object(check._query_metrics, '_fetch_statement_texts', return_value={key: 'SELECT ID FROM T'}),
        ):
            check._query_metrics.run_job()
            check._query_metrics.run_job()
    for stream in ('dbm-metadata', 'dbm-metrics', 'dbm-samples'):
        events = aggregator.get_event_platform_events(stream)
        assert [event['database_instance'] for event in events] == expected
        assert all(event['host'] == 'db2.example.com' for event in events)
        if stream == 'dbm-metadata':
            assert all(f"db:{instance['db']}" not in event['tags'] for event in events)
    for identifier in expected:
        aggregator.assert_metric(
            'ibm_db2.connection.active',
            value=1,
            tags=[
                'team:test',
                f"db:{instance['db']}",
                'database_hostname:db2.example.com',
                f'database_instance:{identifier}',
            ],
        )


@pytest.mark.parametrize('dbm, enabled', [(False, True), (True, False), (True, True)])
@pytest.mark.parametrize('activity_enabled', [False, True])
def test_query_metrics_initialization_health(
    instance: dict, aggregator: AggregatorStub, dbm: bool, enabled: bool, activity_enabled: bool
):
    """Initialization carries the assigned check ID and feature state, without duplicate events on subsequent runs."""
    instance.update(dbm=dbm, query_metrics={'enabled': enabled}, query_activity={'enabled': activity_enabled})
    check = IbmDb2Check('ibm_db2', {}, [instance])
    check.check_id = 'ibm_db2:assigned-id'
    with mock.patch.object(check._connection, 'connect'):
        check.check(instance)
        check.check(instance)
    events = aggregator.get_event_platform_events('dbm-health')
    assert len(events) == int(dbm)
    if dbm:
        event = events[0]
        assert event['category'] == 'ibm_db2'
        assert event['name'] == 'initialization'
        assert event['status'] == 'ok'
        assert event['check_id'] == 'ibm_db2:assigned-id'
        assert event['data']['database_instance'] == check.database_identifier
        assert event['data']['features'] == [
            {'key': 'query_metrics', 'name': 'Query Metrics', 'enabled': enabled},
            {'key': 'query_activity', 'name': 'Query Activity', 'enabled': activity_enabled},
        ]
        assert instance['password'] not in stdlib_json.dumps(event)


def test_query_metrics_health_tags(instance: dict, aggregator: AggregatorStub):
    """Health events exclude internal tags from both configuration and the runner, retaining ordinary tags."""
    instance.update(dbm=True, tags=['env:test', 'dd.internal.resource:configured'])
    check = IbmDb2Check('ibm_db2', {}, [instance])
    check.health.submit_health_event(
        name=HealthEvent.MISSED_COLLECTION,
        status=HealthStatus.WARNING,
        tags=['job:query-metrics', 'dd.internal.resource:runner'],
    )
    event = aggregator.get_event_platform_events('dbm-health')[0]
    assert event['category'] == 'ibm_db2'
    assert 'env:test' in event['tags']
    assert 'job:query-metrics' in event['tags']
    assert not any(tag.startswith('dd.internal') for tag in event['tags'])


@pytest.mark.parametrize(
    'error, sqlstate',
    [
        (Exception('SQL0551N SECRET SQLSTATE=42501 SQLCODE=-551'), '42501'),
        (Exception('SQL0952N SECRET SQLSTATE=57014 SQLCODE=-952'), '57014'),
        (Db2ConnectionError('SECRET'), None),
    ],
)
def test_query_metrics_error_health(instance: dict, aggregator: AggregatorStub, error: Exception, sqlstate: str | None):
    """Actual job failures emit database identity and SQLSTATE without copying potentially sensitive error text."""
    instance['dbm'] = True
    check = IbmDb2Check('ibm_db2', {}, [instance])
    collector = check._query_metrics
    with (
        mock.patch.object(collector._connection, 'ensure_connected') as connect,
        mock.patch('ibm_db.prepare') as prepare,
    ):
        if isinstance(error, Db2ConnectionError):
            connect.side_effect = error
        else:
            prepare.side_effect = error
        collector.run_job_loop([])
        collector.wait_for_completion()
    events = [event for event in aggregator.get_event_platform_events('dbm-health') if event['name'] == 'unknown_error']
    assert len(events) == 1
    event = events[0]
    assert event['category'] == 'ibm_db2'
    assert event['status'] == 'error'
    assert event['data']['database_instance'] == check.database_identifier
    assert event['data']['job_name'] == 'query-metrics'
    assert event['data'].get('sqlstate') == sqlstate
    assert 'SECRET' not in stdlib_json.dumps(event)


@pytest.mark.parametrize('as_bytes', [False, True])
def test_query_metrics_payload_batches(instance: dict, monkeypatch: pytest.MonkeyPatch, as_bytes: bool):
    """Splitting respects encoded byte limits without losing rows, counters, or collection metadata."""
    instance['dbm'] = True
    collector = IbmDb2Check('ibm_db2', {}, [instance])._query_metrics
    wrapper = {'host': 'db2-test', 'database_instance': 'db2-test', 'timestamp': 1234, 'min_collection_interval': 10}
    rows = [
        {'query': 'SELECT "' + '表' * 60 + '"', 'query_signature': str(i), 'count': i + 1, 'time': (i + 1) * 1000}
        for i in range(4)
    ]

    def serialize(value: dict, **kwargs) -> str | bytes:
        text = stdlib_json.JSONEncoder(ensure_ascii=False, **kwargs).encode(value)
        return text.encode('utf-8') if as_bytes else text

    monkeypatch.setattr(query_metrics, 'METRICS_PAYLOAD_MAX_BYTES', 700)
    with mock.patch.object(query_metrics.json, 'dumps', side_effect=serialize):
        payloads = list(collector._get_query_metrics_payloads(wrapper, rows))
    assert len(payloads) > 1
    decoded_rows = []
    for payload in payloads:
        assert len(payload.encode('utf-8') if isinstance(payload, str) else payload) < 700
        decoded = stdlib_json.loads(payload)
        decoded_rows.extend(decoded.pop('ibm_db2_rows'))
        assert decoded == wrapper
    assert decoded_rows == rows


def test_query_metrics_oversized_row(instance: dict, monkeypatch: pytest.MonkeyPatch, aggregator: AggregatorStub):
    """An oversized row is dropped without losing its neighboring rows or logging SQL text."""
    instance['dbm'] = True
    check = IbmDb2Check('ibm_db2', {}, [instance])
    rows = [{'query': 'SELECT A', 'count': 1}, {'query': 'X' * 1000, 'count': 2}, {'query': 'SELECT B', 'count': 3}]
    monkeypatch.setattr(query_metrics, 'METRICS_PAYLOAD_MAX_BYTES', 200)
    with mock.patch.object(check.log, 'warning') as warning:
        payloads = list(check._query_metrics._get_query_metrics_payloads({'host': 'db2-test'}, rows))
    actual = [row for payload in payloads for row in stdlib_json.loads(payload)['ibm_db2_rows']]
    assert actual == [rows[0], rows[2]]
    warning.assert_called_once()
    assert rows[1]['query'] not in str(warning.call_args)
    aggregator.assert_metric(
        'dd.ibm_db2.statement_metrics.rows_dropped',
        value=1,
        hostname=check.reported_hostname,
        tags=check.debug_stats_kwargs(tags=['reason:payload_too_large'])['tags'],
    )


@pytest.mark.parametrize('query_metrics_config', [False, [], 0, ''])
def test_invalid_query_metrics_config(instance: dict, query_metrics_config: object):
    """Invalid query-metrics settings must fail initialization instead of enabling collection."""
    instance.update(dbm=True, query_metrics=query_metrics_config)
    with pytest.raises(ConfigurationError, match='query_metrics'):
        IbmDb2Check('ibm_db2', {}, [instance])


@pytest.mark.parametrize(
    'config, enabled, interval',
    [
        ({}, True, 10),
        ({'query_metrics': None}, True, 10),
        ({'query_metrics': {}}, True, 10),
        ({'query_metrics': {'enabled': True, 'collection_interval': 30}}, True, 30),
        ({'query_metrics': {'enabled': False, 'collection_interval': 30}}, False, 30),
    ],
)
def test_query_metrics_collection_controls(
    instance: dict, monkeypatch: pytest.MonkeyPatch, config: dict, enabled: bool, interval: int
):
    """Disabling metrics prevents collection; enabled jobs respect the configured cadence."""
    monkeypatch.setenv('DBM_THREADED_JOB_RUN_SYNC', 'true')
    instance.update(dbm=True, min_collection_interval=0, **config)
    collector = IbmDb2Check('ibm_db2', {}, [instance])._query_metrics
    with (
        mock.patch.object(collector, 'run_job') as collect,
        mock.patch('datadog_checks.base.utils.db.utils.time.time', return_value=100) as clock,
    ):
        collector.run_job_loop([])
        assert collect.call_count == int(enabled)
        clock.return_value = 100 + interval - 1
        collector.run_job_loop([])
        assert collect.call_count == int(enabled)
        clock.return_value = 100 + interval
        collector.run_job_loop([])
        assert collect.call_count == 2 * int(enabled)


@pytest.mark.parametrize('interval, effective_interval', [(0, 15), (-1, 15), (None, 15), (30, 30)])
def test_custom_queries_collection_interval(
    instance: dict,
    aggregator: AggregatorStub,
    monkeypatch: pytest.MonkeyPatch,
    interval: int | None,
    effective_interval: int,
):
    """Custom queries retain their metric prefix and follow the Agent's effective scheduling interval."""
    monkeypatch.setenv('DBM_THREADED_JOB_RUN_SYNC', 'true')
    instance.update(
        min_collection_interval=interval,
        custom_queries=[{'metric_prefix': 'app', 'query': 'SELECT 1', 'columns': [{'name': 'value', 'type': 'gauge'}]}],
    )
    check = IbmDb2Check('ibm_db2', {}, [instance])
    check._custom_metrics._connection.conn = mock.Mock()
    with (
        mock.patch.object(check._custom_metrics._connection, 'iter_rows', side_effect=lambda *args: iter([(1,)])),
        mock.patch('datadog_checks.base.utils.db.utils.time.time', return_value=100) as clock,
    ):
        check.run_async_jobs(check.tags)
        clock.return_value += effective_interval - 1
        check.run_async_jobs(check.tags)
        clock.return_value += 1
        check.run_async_jobs(check.tags)
    aggregator.assert_metric('app.value', value=1, count=2)


@pytest.mark.parametrize('job_name', ['custom-queries', 'query-metrics'])
def test_background_jobs_collect_with_zero_interval(instance: dict, monkeypatch: pytest.MonkeyPatch, job_name: str):
    """A zero configured interval must not stop a background job before its first collection."""
    monkeypatch.delenv('DBM_THREADED_JOB_RUN_SYNC', raising=False)
    instance.update(
        min_collection_interval=0,
        dbm=job_name == 'query-metrics',
        custom_queries=[{'metric_prefix': 'app', 'query': 'SELECT 1', 'columns': [{'name': 'value', 'type': 'gauge'}]}],
    )
    check = IbmDb2Check('ibm_db2', {}, [instance])
    collector = check._custom_metrics if job_name == 'custom-queries' else check._query_metrics
    collected = Event()
    with mock.patch.object(collector, 'run_job', side_effect=collected.set):
        try:
            collector.run_job_loop(check.tags)
            assert collected.wait(timeout=2), f'{job_name} stopped before collecting'
        finally:
            collector.cancel()
            collector.wait_for_completion()


@pytest.mark.parametrize(
    'config, timeout',
    [
        ({}, 10),
        ({'query_metrics': None}, 10),
        ({'query_metrics': {}}, 10),
        ({'query_metrics': {'query_timeout': 7}}, 7),
    ],
)
def test_query_metrics_statement_timeout(instance: dict, config: dict, timeout: int):
    """Both counter scans and text lookups apply the default or configured driver timeout."""
    instance.update(dbm=True, **config)
    collector = IbmDb2Check('ibm_db2', {}, [instance])._query_metrics
    with (
        mock.patch.object(collector._connection, 'ensure_connected'),
        mock.patch('ibm_db.prepare') as prepare,
        mock.patch('ibm_db.execute'),
        mock.patch('ibm_db.fetch_assoc', return_value=False),
        mock.patch('ibm_db.free_stmt'),
    ):
        collector.run_job()
        collector._fetch_statement_texts({(0, '01', datetime(2026, 1, 1))})
    assert len(prepare.call_args_list) == 2
    for call in prepare.call_args_list:
        assert call.args[2] == {query_metrics.ibm_db.SQL_ATTR_QUERY_TIMEOUT: timeout}


def test_query_metrics_recover_after_text_lookup_failure(instance: dict, aggregator: AggregatorStub):
    instance['dbm'] = True
    check = IbmDb2Check('ibm_db2', {}, [instance])
    collector = check._query_metrics
    inserted = datetime(2026, 1, 1)
    counters = ('count', 'time', 'cpu_time', 'rows_read', 'rows_returned', 'lock_wait_time', 'lock_waits')

    def snapshot(cached_count: int, uncached_count: int) -> list[dict | bool]:
        return [
            {
                'member': 0,
                'executable_id': executable_id,
                'insert_timestamp': inserted,
                **dict.fromkeys(counters, count),
            }
            for executable_id, count in ((b'\x01', cached_count), (b'\x02', uncached_count))
        ] + [False]

    with (
        mock.patch.object(collector._connection, 'ensure_connected'),
        mock.patch('ibm_db.prepare'),
        mock.patch('ibm_db.execute'),
        mock.patch('ibm_db.free_stmt'),
        mock.patch(
            'ibm_db.fetch_assoc',
            side_effect=snapshot(10, 10) + snapshot(12, 10) + snapshot(15, 15) + snapshot(18, 18),
        ),
        mock.patch.object(
            collector,
            '_fetch_statement_texts',
            side_effect=[
                {(0, '01', inserted): 'SELECT A FROM T'},
                Db2ConnectionError('text lookup failed'),
                {(0, '02', inserted): 'SELECT B FROM T'},
            ],
        ),
    ):
        collector.run_job()
        collector.run_job()
        assert len(aggregator.get_event_platform_events('dbm-metrics')) == 1

        with pytest.raises(Db2ConnectionError, match='text lookup failed'):
            collector.run_job()
        assert len(aggregator.get_event_platform_events('dbm-metrics')) == 1

        collector.run_job()

    payloads = aggregator.get_event_platform_events('dbm-metrics')
    assert len(payloads) == 2
    aggregator.assert_metric('dd.ibm_db2.operation.error', value=1, hostname=check.reported_hostname)
    aggregator.assert_metric('dd.ibm_db2.operation.time', hostname=check.reported_hostname)
    for name in ('hits', 'misses', 'fetched'):
        aggregator.assert_metric(f'dd.ibm_db2.statement_metrics.lookup.{name}', value=1)
    rows = {row['query']: row for row in payloads[-1]['ibm_db2_rows']}
    assert set(rows) == {'SELECT A FROM T', 'SELECT B FROM T'}
    for query, expected in (('SELECT A FROM T', 6), ('SELECT B FROM T', 8)):
        row = rows[query]
        assert row['count'] == expected
        assert row['time'] == expected * 1_000_000
        assert row['cpu_time'] == expected * 1_000
        assert row['rows_read'] == expected
        assert row['rows_returned'] == expected
        assert row['lock_wait_time'] == expected * 1_000_000
        assert row['lock_waits'] == expected


@pytest.mark.parametrize(
    'init_config, instance_config, expected',
    [
        ({}, {}, ''),
        ({}, {'service': 'orders'}, 'orders'),
        ({'service': 'shared'}, {}, 'shared'),
        ({'service': 'shared'}, {'service': 'orders'}, 'orders'),
        ({'service': 'shared'}, {'service': ''}, 'shared'),
    ],
)
def test_query_metrics_service_and_metadata(
    instance: dict, aggregator: AggregatorStub, init_config: dict, instance_config: dict, expected: str
):
    """Metrics carry query metadata; instance service overrides shared service in both metrics and FQT."""
    instance.update(dbm=True, **instance_config)
    check = IbmDb2Check('ibm_db2', init_config, [instance])
    inserted = datetime(2026, 1, 1)
    counters = ('count', 'time', 'cpu_time', 'rows_read', 'rows_returned', 'lock_wait_time', 'lock_waits')
    snapshots = [
        {'member': 0, 'executable_id': b'\x01', 'insert_timestamp': inserted, **dict.fromkeys(counters, count)}
        for count in (1, 2)
    ]
    collector = check._query_metrics
    with (
        mock.patch.object(collector._connection, 'ensure_connected'),
        mock.patch('ibm_db.prepare'),
        mock.patch('ibm_db.execute'),
        mock.patch('ibm_db.free_stmt'),
        mock.patch('ibm_db.fetch_assoc', side_effect=[snapshots[0], False, snapshots[1], False]),
        mock.patch.object(collector, '_fetch_statement_texts', return_value={(0, '01', inserted): 'SELECT ID FROM T'}),
        mock.patch(
            'datadog_checks.base.utils.db.query_metrics.obfuscation.obfuscate_sql_with_metadata',
            return_value={
                'query': 'SELECT ID FROM T',
                'metadata': {'tables': ['T'], 'commands': ['SELECT'], 'comments': ["/* service='datadog-agent' */"]},
            },
        ) as obfuscate,
    ):
        collector.run_job()
        collector.run_job()
    for stream in ('dbm-metrics', 'dbm-samples'):
        events = aggregator.get_event_platform_events(stream)
        assert len(events) == 1
        assert events[0]['service'] == expected
    row = aggregator.get_event_platform_events('dbm-metrics')[0]['ibm_db2_rows'][0]
    assert row['dd_tables'] == ['T']
    assert row['dd_commands'] == ['SELECT']
    assert stdlib_json.loads(obfuscate.call_args.args[1])['collect_comments'] is True
    event = aggregator.get_event_platform_events('dbm-samples')[0]
    assert event['db']['metadata']['comments'] == ["/* service='datadog-agent' */"]


def test_full_query_text_refresh(instance: dict, aggregator: AggregatorStub):
    """Text events retain query identity and metadata, suppress repeats, and refresh after the TTL."""
    instance.update(dbm=True, service='db2-test', tags=['team:dbm', 'dd.internal.secret:test'])
    clock = mock.Mock(return_value=0)
    with mock.patch.object(query_metrics, 'TTLCache', side_effect=lambda **kwargs: TTLCache(timer=clock, **kwargs)):
        check = IbmDb2Check('ibm_db2', {}, [instance])
    statement = ObfuscationResult(
        obfuscated_query='SELECT ID FROM APP.ORDERS WHERE ID > ?',
        query_signature='test-signature',
        tables=['APP.ORDERS'],
        commands=['SELECT'],
        comments=None,
    )
    check._query_metrics._submit_full_query_text(statement)
    check._query_metrics._submit_full_query_text(statement)
    events = aggregator.get_event_platform_events('dbm-samples')
    assert len(events) == 1
    event = events[0]
    assert event['dbm_type'] == 'fqt'
    assert event['ddsource'] == 'ibm_db2'
    assert event['database_instance'] == check.database_identifier
    assert event['host'] == check.reported_hostname
    assert event['service'] == 'db2-test'
    assert event['ddagentversion'] == check.agent_version
    assert event['timestamp'] > 0
    assert set(event['ddtags'].split(',')) == {
        'team:dbm',
        f"db:{instance['db']}",
        f'database_hostname:{check.reported_hostname}',
        f'database_instance:{check.database_identifier}',
    }
    assert event['db'] == {
        'instance': instance['db'],
        'query_signature': 'test-signature',
        'statement': 'SELECT ID FROM APP.ORDERS WHERE ID > ?',
        'metadata': {'tables': ['APP.ORDERS'], 'commands': ['SELECT'], 'comments': None},
    }
    clock.return_value = query_metrics.FULL_QUERY_TEXT_REFRESH_INTERVAL
    check._query_metrics._submit_full_query_text(statement)
    assert len(aggregator.get_event_platform_events('dbm-samples')) == 2


@pytest.mark.parametrize('host', [None, 'db2.example.test'])
@pytest.mark.parametrize('fails', [False, True])
def test_connection_logs_omit_credentials(
    instance: dict, caplog: pytest.LogCaptureFixture, host: str | None, fails: bool
):
    # Both connection-string logging and echoed driver diagnostics can expose a partial credential.
    password = 'db2-log-prefix;db2-log-suffix'
    check = IbmDb2Check('ibm_db2', {}, [{**instance, 'host': host, 'password': password}])
    connection = Db2Connection(check, check._config, autocommit=False, query_timeout=10)
    failure = RuntimeError(f'Authentication diagnostic included {password} SQLSTATE=08001 SQLCODE=-30082')
    with (
        caplog.at_level('DEBUG'),
        mock.patch('ibm_db.connect', return_value=object(), side_effect=failure if fails else None),
    ):
        connection.connect()

    assert 'Attempting to connect to Db2' in caplog.text
    assert 'db2-log-prefix' not in caplog.text
    assert 'db2-log-suffix' not in caplog.text
    assert (connection.conn is None) is fails
    assert ('SQLCODE=-30082 SQLSTATE=08001' in caplog.text) is fails


def test_retry_connection(aggregator, instance):
    ibmdb2 = IbmDb2Check('ibm_db2', {}, [instance])
    conn1 = mock.MagicMock()
    ibmdb2._connection.conn = conn1

    def mock_exception(*args, **kwargs):
        raise Db2ConnectionError("[IBM][CLI Driver] CLI0106E  Connection is closed. SQLSTATE=08003")

    with mock.patch('ibm_db.exec_immediate', side_effect=mock_exception) as execute:
        with mock.patch('ibm_db.connect', return_value=mock.MagicMock()):
            with pytest.raises(Db2ConnectionError, match='CLI0106E  Connection is closed. SQLSTATE=08003'):
                ibmdb2.check(instance)
        # new connection made
        assert ibmdb2._connection.conn != conn1
    assert execute.call_count == 2
    for call in execute.call_args_list:
        assert call.args[1].startswith("/* DDIGNORE */ /* service='datadog-agent' */ SELECT ")
    aggregator.assert_service_check(IbmDb2Check.SERVICE_CHECK_CONNECT, IbmDb2Check.OK)


def test_fails_to_reconnect(aggregator, instance):
    ibmdb2 = IbmDb2Check('ibm_db2', {}, [instance])
    conn1 = mock.MagicMock()
    ibmdb2._connection.conn = conn1

    def mock_exception(*args, **kwargs):
        raise Db2ConnectionError("[IBM][CLI Driver] CLI0106E  Connection is closed. SQLSTATE=08003")

    with mock.patch('ibm_db.exec_immediate', side_effect=mock_exception):
        with mock.patch('ibm_db.connect', side_effect=mock_exception):
            with pytest.raises(Db2ConnectionError, match='Unable to create new connection'):
                ibmdb2.check(instance)
        # new connection could not be made
        assert ibmdb2._connection.conn is None
    aggregator.assert_service_check(IbmDb2Check.SERVICE_CHECK_CONNECT, IbmDb2Check.CRITICAL)


def test_ok_service_check_is_emitted_on_every_check_run(instance, aggregator):
    ibmdb2 = IbmDb2Check('ibm_db2', {}, [instance])
    ibmdb2._connection.conn = mock.MagicMock()
    with mock.patch('ibm_db.exec_immediate'):
        ibmdb2.check(instance)
    aggregator.assert_service_check(IbmDb2Check.SERVICE_CHECK_CONNECT, IbmDb2Check.OK)


def test_query_function_error(aggregator, instance):
    exception_msg = (
        '[IBM][CLI Driver][DB2/NT64] SQL0440N  No authorized routine named "MON_GET_INSTANCE" of type '
        '"FUNCTION" having compatible arguments was found.  SQLSTATE=42884'
    )

    def query_instance(*args, **kwargs):
        raise Exception(exception_msg)

    ibmdb2 = IbmDb2Check('ibm_db2', {}, [instance])
    ibmdb2.log = mock.MagicMock()
    ibmdb2._connection.conn = mock.MagicMock()
    ibmdb2._connection.connect = mock.MagicMock()
    ibmdb2.query_instance = query_instance

    with pytest.raises(Exception):
        ibmdb2.query_instance()
        ibmdb2.log.warning.assert_called_with('Encountered error running `%s`: %s', 'query_instance', exception_msg)


def test_non_connection_errors_are_ignored(aggregator, instance):
    erroring_query = mock.Mock(side_effect=Exception("I'm broken"))
    erroring_query.__name__ = 'Erroring query'

    ibmdb2 = IbmDb2Check('ibm_db2', {}, [instance])
    ibmdb2._connection.conn = mock.MagicMock()
    ibmdb2._connection.connect = mock.MagicMock()
    ibmdb2._query_methods = (mock.Mock(), erroring_query, mock.Mock())

    ibmdb2.check(instance)
    for query_method in ibmdb2._query_methods:
        query_method.assert_called()


def test_connection_errors_stops_execution(aggregator, instance):
    erroring_query = mock.Mock(side_effect=Db2ConnectionError("I'm broken"))
    erroring_query.__name__ = 'Erroring query'

    ibmdb2 = IbmDb2Check('ibm_db2', {}, [instance])
    ibmdb2._connection.conn = mock.MagicMock()
    ibmdb2._connection.connect = mock.MagicMock()
    ibmdb2._query_methods = (mock.Mock(), erroring_query, mock.Mock())

    with pytest.raises(Db2ConnectionError):
        ibmdb2.check(instance)

    ibmdb2._query_methods[0].assert_called()
    ibmdb2._query_methods[1].assert_called()
    ibmdb2._query_methods[2].assert_not_called()


def test_parse_version(instance):
    raw_version = '11.01.0202'
    check = IbmDb2Check('ibm_db2', {}, [instance])
    expected = {
        'major': '11',
        'minor': '1',
        'mod': '2',
        'fix': '2',
    }
    assert check.parse_version(raw_version) == expected


def test_get_connection_data():
    expected = 'database=db1;hostname=host1;port=1000;protocol=tcpip;uid=user1;pwd=pass1'
    assert (expected, '', '') == get_connection_data('db1', 'user1', 'pass1', 'host1', 1000, 'none', None, None)

    expected = (
        'database=db1;hostname=host1;port=1000;protocol=tcpip;uid=user1;pwd=pass1;'
        'security=ssl;sslservercertificate=/path/cert'
    )
    assert (expected, '', '') == get_connection_data('db1', 'user1', 'pass1', 'host1', 1000, 'none', '/path/cert', None)

    expected = 'database=db1;hostname=host1;port=1000;protocol=tcpip;uid=user1;pwd=pass1;connecttimeout=1'
    assert (expected, '', '') == get_connection_data('db1', 'user1', 'pass1', 'host1', 1000, 'none', None, 1)


def test_cancel_closes_check_and_custom_query_connections(instance):
    instance['custom_queries'] = [{'metric_prefix': 'ibm_db2', 'query': 'SELECT 1', 'columns': [{}]}]
    check = IbmDb2Check('ibm_db2', {}, [instance])
    check_conn = mock.MagicMock()
    job_conn = mock.MagicMock()
    check._connection.conn = check_conn
    check._custom_metrics._connection.conn = job_conn

    with mock.patch('ibm_db.close') as close:
        check.cancel()

    close.assert_has_calls([mock.call(job_conn), mock.call(check_conn)], any_order=True)


@pytest.mark.parametrize(
    'options, expected',
    [
        ({}, {'enabled': False, 'collection_interval': 10}),
        ({'query_activity': None}, {'enabled': False, 'collection_interval': 10}),
        ({'query_activity': {'enabled': True}}, {'enabled': True, 'collection_interval': 10}),
        ({'query_activity': {'collection_interval': 1}}, {'enabled': False, 'collection_interval': 1}),
        (
            {'query_activity': {'enabled': None, 'collection_interval': None}},
            {'enabled': False, 'collection_interval': 10},
        ),
    ],
)
def test_query_activity_config_defaults(instance: dict, options: dict, expected: dict):
    """Old configurations keep sampling disabled, and partial/null options retain usable scheduling defaults."""
    instance.update(options)
    check = IbmDb2Check('ibm_db2', {}, [instance])
    assert check._config.query_activity.model_dump() == expected


@pytest.mark.parametrize('interval', [0, 0.5, -1, 'invalid'])
def test_query_activity_invalid_interval(instance: dict, interval: object):
    """Reject unusable sampling cadences before a background collector can be started."""
    instance['query_activity'] = {'enabled': True, 'collection_interval': interval}
    with pytest.raises(ConfigurationError):
        IbmDb2Check('ibm_db2', {}, [instance])


@pytest.mark.parametrize('enabled', [True, False])
@pytest.mark.parametrize(
    'field, value',
    [
        *[('collection_interval', value) for value in (0, -1, float('nan'), float('inf'))],
        *[(field, value) for field in ('max_tables', 'max_columns', 'max_query_duration') for value in (0, -1, 0.5)],
        ('include_schemas', 1),
        ('exclude_tables', 1),
    ],
)
def test_invalid_schema_settings(instance: dict, enabled: bool, field: str, value: object):
    """Invalid schema settings must give a field-specific error even when collection is disabled."""
    instance.update(dbm=True, collect_schemas={'enabled': enabled, field: value})
    with pytest.raises(ConfigurationError, match=field):
        IbmDb2Check('ibm_db2', {}, [instance])


@pytest.mark.parametrize(
    'settings, interval, enabled',
    [
        ({'collection_interval': 0.5}, 0.5, True),
        ({'collection_interval': 0.5, 'enabled': False}, 0.5, False),
        (None, 600, True),
        (
            dict.fromkeys(
                (
                    'enabled',
                    'collection_interval',
                    'max_tables',
                    'max_columns',
                    'max_query_duration',
                    'include_schemas',
                    'exclude_schemas',
                    'include_tables',
                    'exclude_tables',
                )
            ),
            600,
            True,
        ),
    ],
)
def test_schema_collection_configuration(
    instance: dict,
    aggregator: AggregatorStub,
    monkeypatch: pytest.MonkeyPatch,
    settings: dict | None,
    interval: float,
    enabled: bool,
):
    """Fractional intervals schedule correctly and null settings still produce usable default snapshots."""
    monkeypatch.setenv('DBM_THREADED_JOB_RUN_SYNC', 'true')
    instance.update(dbm=True, collect_schemas=settings)
    job = IbmDb2Check('ibm_db2', {}, [instance])._schema_collection
    with (
        mock.patch.object(job._connection, 'ensure_connected'),
        mock.patch('ibm_db.server_info', return_value=mock.Mock(DBMS_VER='11.01.0404', DB_CODEPAGE=1208)),
        mock.patch('ibm_db.prepare') as prepare,
        mock.patch('ibm_db.execute'),
        mock.patch('ibm_db.free_stmt'),
        mock.patch('ibm_db.fetch_assoc', return_value=False),
        mock.patch('datadog_checks.base.utils.db.utils.time.time', return_value=10000) as clock,
    ):
        job.run_job_loop([])
        clock.return_value = 10000 + interval / 2
        job.run_job_loop([])
        assert len(aggregator.get_event_platform_events('dbm-metadata')) == int(enabled)
        clock.return_value = 10000 + interval
        job.run_job_loop([])
    events = aggregator.get_event_platform_events('dbm-metadata')
    assert len(events) == 2 * int(enabled)
    assert all(event['kind'] == 'ibm_db2_databases' and event['collection_interval'] == interval for event in events)
    # The null timeout must retain a positive driver limit; building SQL also exercises null filters/limits.
    if enabled:
        assert prepare.call_args.args[2] == {ibm_db.SQL_ATTR_QUERY_TIMEOUT: 60}
        assert query_metrics.classify_statement_text(prepare.call_args.args[1]) is query_metrics.TextKind.EXCLUDED
    else:
        prepare.assert_not_called()


@pytest.mark.parametrize(
    'version, codepage, supported',
    [('11.01.0403', 1208, False), ('11.01.0404', 1208, True), ('11.05.0501', 1252, False), ('12.01.0500', 1208, True)],
)
def test_schema_collection_compatibility(
    instance: dict, aggregator: AggregatorStub, version: str, codepage: int, supported: bool
):
    """Unsupported databases warn once without running catalog SQL or suppressing ordinary metadata and metrics."""
    instance['dbm'] = True
    check = IbmDb2Check('ibm_db2', {}, [instance])
    job = check._schema_collection
    with (
        mock.patch.object(job._connection, 'ensure_connected'),
        mock.patch('ibm_db.server_info', return_value=mock.Mock(DBMS_VER=version, DB_CODEPAGE=codepage)) as info,
        mock.patch('ibm_db.prepare') as prepare,
        mock.patch('ibm_db.execute'),
        mock.patch('ibm_db.free_stmt'),
        mock.patch('ibm_db.fetch_assoc', return_value=False),
        mock.patch.object(check.log, 'warning') as warning,
    ):
        job.run_job()
        job.run_job()
    assert info.call_count == 1
    assert prepare.call_count == 2 * int(supported)
    assert warning.call_count == int(not supported)
    if not supported:
        assert '11.1.4.4+' in warning.call_args.args[0]
        assert 'UTF-8' in warning.call_args.args[0]
        assert 'restart the Agent' in warning.call_args.args[0]
    check._send_database_instance_metadata()
    with mock.patch.object(check._connection, 'iter_rows', return_value=[{'total_connections': 1}]):
        check._metrics.query_instance()
    aggregator.assert_metric('ibm_db2.connection.active', value=1)
    events = aggregator.get_event_platform_events('dbm-metadata')
    assert sum(event['kind'] == 'ibm_db2_databases' for event in events) == 2 * int(supported)
    assert any(event['kind'] != 'ibm_db2_databases' for event in events)


def test_schema_connection_retry(instance: dict, aggregator: AggregatorStub):
    """A failed worker connection skips collection but allows the next run to recover."""
    instance['dbm'] = True
    job = IbmDb2Check('ibm_db2', {}, [instance])._schema_collection
    with (
        mock.patch.object(job._connection, 'ensure_connected', side_effect=[Db2ConnectionError(), object()]),
        mock.patch('ibm_db.server_info', return_value=mock.Mock(DBMS_VER='11.05.0501', DB_CODEPAGE=1208)),
        mock.patch('ibm_db.prepare'),
        mock.patch('ibm_db.execute'),
        mock.patch('ibm_db.free_stmt'),
        mock.patch('ibm_db.fetch_assoc', return_value=False),
    ):
        job.run_job()
        assert not aggregator.get_event_platform_events('dbm-metadata')
        job.run_job()
    assert len(aggregator.get_event_platform_events('dbm-metadata')) == 1


@pytest.mark.parametrize('dbm', [False, True])
def test_resource_queries_require_dbm_and_preserve_baseline_on_failure(
    instance: dict, aggregator: AggregatorStub, monkeypatch: pytest.MonkeyPatch, dbm: bool
):
    instance.update(dbm=dbm, index_metrics={'enabled': True}, table_metrics={'enabled': True})
    check = IbmDb2Check('ibm_db2', {}, [instance])
    monkeypatch.setattr(check._connection, 'conn', object())
    reconnect = mock.Mock()
    monkeypatch.setattr(check._connection, 'connect', reconnect)
    monkeypatch.setattr(check, 'collect_metadata', lambda: None)
    monkeypatch.setattr(check, 'run_async_jobs', lambda _: None)
    baseline = dict.fromkeys(queries.DATABASE_TABLE_COLUMNS, 0)
    baseline.update(db_status='ACTIVE', appls_cur_cons=3)

    def execute(_connection: object, query: str) -> Iterator[dict[str, object]]:
        if 'total_cpu_time' in query:
            raise RuntimeError('SQLCODE=-206 SQLSTATE=42703')
        return iter([baseline] if 'MON_GET_DATABASE' in query else [])

    execute_sql = mock.Mock(side_effect=execute)
    monkeypatch.setattr('ibm_db.exec_immediate', execute_sql)
    monkeypatch.setattr('ibm_db.fetch_assoc', lambda cursor: next(cursor, False))

    check.check(instance)

    statements = [call.args[1] for call in execute_sql.call_args_list]
    for marker in ('total_cpu_time', 'MON_GET_INDEX', 'MON_GET_TABLE('):
        assert any(marker in statement for statement in statements) == dbm
    reconnect.assert_not_called()
    aggregator.assert_metric('ibm_db2.application.active', value=3, count=1)
    aggregator.assert_metric('ibm_db2.cpu.time', count=0)
    aggregator.assert_service_check(check.SERVICE_CHECK_STATUS, status=check.OK, count=1)


@pytest.mark.parametrize('usage_allowed', [True, False])
def test_index_metrics_fall_back_to_usage_until_next_interval(
    aggregator: AggregatorStub,
    instance: dict,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    usage_allowed: bool,
):
    check = IbmDb2Check('ibm_db2', {}, [instance])
    check._connection.conn = mock.Mock()
    check._connection.connect = mock.Mock()
    now = 10.0
    monkeypatch.setattr('datadog_checks.ibm_db2.metrics.monotonic', lambda: now)
    denied = Exception('SQLCODE=-551 SQLSTATE=42501')
    execute = mock.Mock(side_effect=[denied, object() if usage_allowed else denied, object()])
    monkeypatch.setattr('ibm_db.exec_immediate', execute)
    usage = {
        'table_schema': 'S ',
        'table_name': 'T ',
        'index_schema': 'I ',
        'index_name': 'T_IDX ',
        'scans': 21,
        'only_scans': 8,
        'key_updates': 3,
    }
    rows = [usage, False] if usage_allowed else []
    rows.extend([{**usage, 'size': 4096}, False])
    monkeypatch.setattr('ibm_db.fetch_assoc', mock.Mock(side_effect=rows))
    tags = check.tags + ['schema:S', 'table:T', 'index_schema:I', 'index:T_IDX']
    usage_count = int(usage_allowed)

    check._metrics.query_indexes()
    aggregator.assert_metric('ibm_db2.index.scans', value=21, tags=tags, count=usage_count)
    aggregator.assert_metric('ibm_db2.index.only_scans', value=8, tags=tags, count=usage_count)
    aggregator.assert_metric('ibm_db2.index.key_updates', value=3, tags=tags, count=usage_count)
    aggregator.assert_metric('ibm_db2.index.size', count=0)
    warnings = [record.getMessage() for record in caplog.records if 'Unable to collect Db2 index' in record.message]
    assert len(warnings) == 1
    assert 'SELECT on SYSCAT.INDEXES' in warnings[0]
    assert ('SELECT on SYSCAT.DATAPARTITIONS' in warnings[0]) == usage_allowed
    check._connection.connect.assert_not_called()

    now += 299
    check._metrics.query_indexes()
    aggregator.assert_metric('ibm_db2.index.scans', tags=tags, count=usage_count)
    assert execute.call_count == 2

    now += 1
    check._metrics.query_indexes()
    aggregator.assert_metric('ibm_db2.index.scans', tags=tags, count=usage_count + 1)
    aggregator.assert_metric('ibm_db2.index.size', value=4096, tags=tags, count=1)
