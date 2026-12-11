# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import calendar
import datetime
import json
import logging
from contextlib import contextmanager
from copy import deepcopy
from unittest.mock import MagicMock, call, patch

import pymysql
import pytest

from datadog_checks.mysql import MySql
from datadog_checks.mysql.cursor import CommenterSSCursor
from datadog_checks.mysql.data_observability import EVENT_TRACK_TYPE, MAX_RESULT_ROWS
from datadog_checks.mysql.version_utils import MySQLVersion

from . import common

pytestmark = pytest.mark.unit

_BASE_EPOCH = calendar.timegm(datetime.datetime(2026, 1, 1, 0, 49, 0).timetuple())

BASE_QUERY = {
    'monitor_id': 1,
    'dbname': 'test_db',
    'query': 'SELECT count(*) FROM orders',
    'interval_seconds': 60,
    'query_timeout': 30_000,
    'type': 'freshness',
    'entity': {
        'platform': 'aws',
        'account': '123456',
        'database': 'test_db',
        'schema': 'test_db',
        'table': 'orders',
    },
}

MULTI_QUERIES = [
    BASE_QUERY,
    {
        **deepcopy(BASE_QUERY),
        'monitor_id': 2,
        'query': 'SELECT count(*) FROM users',
        'interval_seconds': 120,
        'entity': {**BASE_QUERY['entity'], 'table': 'users'},
    },
]

CRON_QUERY = {
    **deepcopy(BASE_QUERY),
    'monitor_id': 10,
    'query': 'SELECT 1',
    'schedule': '50 * * * *',
    'interval_seconds': 3600,
}


def _make_do_instance(instance_basic, queries=None, config_id='test-config-123'):
    instance = deepcopy(instance_basic)
    instance['data_observability'] = {
        'enabled': True,
        'run_sync': True,
        'collection_interval': 10,
        'config_id': config_id,
        'queries': queries if queries is not None else [deepcopy(BASE_QUERY)],
    }
    return instance


def _make_mock_conn(rows=None, description=None, open=True):
    mock_conn = MagicMock()
    mock_conn.open = open
    timeout_cursor = MagicMock()
    timeout_cursor.fetchone.return_value = (0,)
    query_cursor = MagicMock()
    query_cursor.description = description or [('count',)]
    result_rows = rows if rows is not None else [(42,)]
    query_cursor.fetchmany.side_effect = lambda size: result_rows[:size]
    mock_conn.cursor.side_effect = lambda cursor_class=None: (
        query_cursor if cursor_class and issubclass(cursor_class, pymysql.cursors.SSCursor) else timeout_cursor
    )
    mock_conn.query_cursor = query_cursor
    mock_conn.timeout_cursor = timeout_cursor
    return mock_conn, query_cursor


def _create_check(instance_basic, queries=None, config_id='test-config-123'):
    instance = _make_do_instance(instance_basic, queries=queries, config_id=config_id)
    check = MySql(common.CHECK_NAME, {}, [instance])
    check._resolved_hostname = 'mysql.test'
    check.version = MySQLVersion('8.0.0', 'MySQL', '')
    check.is_mariadb = False
    return check


def _set_do_conn(check, conn):
    check._connection_manager._create = MagicMock(return_value=conn)


def _mock_do_connections(outcomes):
    iterator = iter(outcomes)

    @contextmanager
    def _get_connection():
        outcome = next(iterator)
        if isinstance(outcome, Exception):
            raise outcome
        yield outcome

    return _get_connection


def _setup_and_run(instance_basic, queries=None, config_id='test-config-123', mock_conn=None):
    if mock_conn is None:
        mock_conn, mock_cursor = _make_mock_conn()
    else:
        mock_cursor = mock_conn.query_cursor
    check = _create_check(instance_basic, queries=queries, config_id=config_id)
    _set_do_conn(check, mock_conn)
    check.data_observability.run_job()
    return check, mock_conn, mock_cursor


def _timeout_calls(mock_conn):
    return [c for c in mock_conn.timeout_cursor.execute.call_args_list if 'sql_select_limit' not in c.args[0]]


def _get_do_event_calls(mock_epe):
    return [call for call in mock_epe.call_args_list if len(call.args) >= 2 and call.args[1] == EVENT_TRACK_TYPE]


def test_no_queries_does_nothing(aggregator, instance_basic):
    check = _create_check(instance_basic, queries=[])
    check._connection_manager._create = MagicMock()

    check.data_observability.run_job()

    check._connection_manager._create.assert_not_called()
    assert not aggregator.metrics('dd.mysql.data_observability.query_executions')


def test_queries_are_sorted_to_minimize_database_and_timeout_changes(instance_basic):
    queries = [
        {
            **deepcopy(BASE_QUERY),
            'monitor_id': 1,
            'dbname': 'warehouse',
            'query': 'SELECT warehouse_30_a',
            'query_timeout': 30_000,
        },
        {
            **deepcopy(BASE_QUERY),
            'monitor_id': 2,
            'dbname': 'analytics',
            'query': 'SELECT analytics_20_a',
            'query_timeout': 20_000,
        },
        {
            **deepcopy(BASE_QUERY),
            'monitor_id': 3,
            'dbname': 'warehouse',
            'query': 'SELECT warehouse_10',
            'query_timeout': 10_000,
        },
        {
            **deepcopy(BASE_QUERY),
            'monitor_id': 4,
            'dbname': 'analytics',
            'query': 'SELECT analytics_20_b',
            'query_timeout': 20_000,
        },
        {
            **deepcopy(BASE_QUERY),
            'monitor_id': 5,
            'dbname': 'warehouse',
            'query': 'SELECT warehouse_30_b',
            'query_timeout': 30_000,
        },
    ]
    check, conn, cursor = _setup_and_run(instance_basic, queries=queries)

    assert check._connection_manager.has_connection('data-observability')
    assert [call.args[0] for call in cursor.execute.call_args_list] == [
        'USE `analytics`',
        'SELECT analytics_20_a',
        'SELECT analytics_20_b',
        'USE `warehouse`',
        'SELECT warehouse_10',
        'SELECT warehouse_30_a',
        'SELECT warehouse_30_b',
    ]
    assert _timeout_calls(conn) == [
        call('SET SESSION max_execution_time = %s', (20_000,)),
        call('SET SESSION max_execution_time = %s', (10_000,)),
        call('SET SESSION max_execution_time = %s', (30_000,)),
    ]


@pytest.mark.parametrize('dbname', ['bad-name', 'bad`name', 'db.name', 'db name', '', 'db;DROP TABLE users'])
def test_invalid_database_name_is_skipped_without_blocking_valid_query(aggregator, instance_basic, dbname, caplog):
    invalid_query = {**deepcopy(BASE_QUERY), 'monitor_id': 2, 'dbname': dbname}
    with caplog.at_level(logging.WARNING):
        _, _, cursor = _setup_and_run(instance_basic, queries=[invalid_query, deepcopy(BASE_QUERY)])

    assert [call.args[0] for call in cursor.execute.call_args_list] == [
        'USE `test_db`',
        BASE_QUERY['query'],
    ]
    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 1
    assert any('Skipping DO query monitor_id=2: Invalid database name' in record.message for record in caplog.records)


@pytest.mark.parametrize('dbname', ['shopist', 'shopist_analytics', 'shopist$raw', 'DB123'])
def test_valid_database_name_is_used(instance_basic, dbname):
    query = {**deepcopy(BASE_QUERY), 'dbname': dbname}
    _, _, cursor = _setup_and_run(instance_basic, queries=[query])

    assert cursor.execute.call_args_list[0].args[0] == f'USE `{dbname}`'


def test_query_failure_database_error(aggregator, instance_basic):
    mock_conn, cursor = _make_mock_conn()
    cursor.execute.side_effect = [None, pymysql.err.ProgrammingError('syntax error')]

    _setup_and_run(instance_basic, mock_conn=mock_conn)

    metrics = aggregator.metrics('dd.mysql.data_observability.query_executions')
    assert len(metrics) == 1
    assert 'status:error' in metrics[0].tags


def test_connection_failure_propagates(instance_basic):
    check = _create_check(instance_basic)
    check._connection_manager._create = MagicMock(side_effect=pymysql.err.OperationalError('Connection refused'))

    with pytest.raises(pymysql.err.OperationalError, match='Connection refused'):
        check.data_observability.run_job()


def test_interface_error_propagates(instance_basic):
    mock_conn, cursor = _make_mock_conn()
    cursor.execute.side_effect = pymysql.err.InterfaceError('connection closed')
    check = _create_check(instance_basic)
    _set_do_conn(check, mock_conn)

    with pytest.raises(pymysql.err.InterfaceError, match='connection closed'):
        check.data_observability.run_job()

    assert not check._connection_manager.has_connection('data-observability')
    assert check.data_observability._session is None


def test_closed_connection_propagates_and_cron_query_is_retried(instance_basic, aggregator, monkeypatch):
    current_time = [float(_BASE_EPOCH + 65)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    failed_conn, failed_cursor = _make_mock_conn(open=False)
    failed_cursor.execute.side_effect = pymysql.err.OperationalError('server closed the connection')
    check = _make_cron_check(instance_basic)
    _set_do_conn(check, failed_conn)

    with pytest.raises(pymysql.err.OperationalError, match='server closed'):
        check.data_observability.run_job()

    assert not check._connection_manager.has_connection('data-observability')

    recovered_conn, recovered_cursor = _make_mock_conn()
    _set_do_conn(check, recovered_conn)
    check.data_observability.run_job()

    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 2
    assert [call.args[0] for call in recovered_cursor.execute.call_args_list] == [
        'USE `test_db`',
        CRON_QUERY['query'],
    ]


def test_query_failure_does_not_block_subsequent(aggregator, instance_basic):
    mock_conn, cursor = _make_mock_conn()
    cursor.execute.side_effect = [
        None,
        pymysql.err.ProgrammingError('table not found'),
        None,
        None,
    ]

    _setup_and_run(instance_basic, queries=deepcopy(MULTI_QUERIES), mock_conn=mock_conn)

    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 2


def test_queries_with_same_monitor_id_all_execute(aggregator, instance_basic):
    queries = [
        {**deepcopy(BASE_QUERY), 'monitor_id': 0, 'query': 'SELECT first_query'},
        {**deepcopy(BASE_QUERY), 'monitor_id': 0, 'query': 'SELECT second_query'},
    ]

    _, _, cursor = _setup_and_run(instance_basic, queries=queries)

    assert [call.args[0] for call in cursor.execute.call_args_list] == [
        'USE `test_db`',
        'SELECT first_query',
        'SELECT second_query',
    ]
    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 2


@pytest.mark.parametrize(
    'is_mariadb,variable,configured_timeout',
    [
        (False, 'max_execution_time', 30_000),
        (True, 'max_statement_time', 30.0),
    ],
    ids=['mysql', 'mariadb'],
)
def test_query_timeout_is_applied(instance_basic, is_mariadb, variable, configured_timeout):
    mock_conn, _ = _make_mock_conn()
    check = _create_check(instance_basic)
    check.is_mariadb = is_mariadb
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()

    assert _timeout_calls(mock_conn) == [
        call(f'SET SESSION {variable} = %s', (configured_timeout,)),
    ]


def test_mysql_56_executes_query_without_unsupported_session_timeout(instance_basic):
    mock_conn, cursor = _make_mock_conn()
    check = _create_check(instance_basic)
    check.version = MySQLVersion('5.6.51', 'MySQL', '')
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()

    assert _timeout_calls(mock_conn) == []
    assert [call.args[0] for call in cursor.execute.call_args_list] == [
        'USE `test_db`',
        BASE_QUERY['query'],
    ]


def test_non_result_query_is_reported_as_error(aggregator, instance_basic):
    mock_conn, cursor = _make_mock_conn()

    def execute(query):
        if not query.startswith('USE'):
            cursor.description = None

    cursor.execute.side_effect = execute
    _setup_and_run(instance_basic, mock_conn=mock_conn)

    metrics = aggregator.metrics('dd.mysql.data_observability.query_executions')
    assert len(metrics) == 1
    assert 'status:error' in metrics[0].tags


def test_streaming_result_is_capped_in_emitted_event(instance_basic):
    # The query's rows go past the cap, as with a LIMIT of its own above it.
    rows = [(row,) for row in range(MAX_RESULT_ROWS + 1)]
    mock_conn, query_cursor = _make_mock_conn(rows=rows, description=[('row',)])
    query_cursor.fetchone.return_value = rows[MAX_RESULT_ROWS]

    with patch.object(MySql, 'event_platform_event') as mock_epe:
        check, conn, _ = _setup_and_run(instance_basic, mock_conn=mock_conn)

    # The rest of the result is left unread: the connection is closed, never the cursor.
    query_cursor.close.assert_not_called()
    conn.close.assert_called_once()
    assert not check._connection_manager.has_connection('data-observability')
    assert check.data_observability._session is None

    payload = json.loads(_get_do_event_calls(mock_epe)[0].args[0])
    assert payload['row_count'] == MAX_RESULT_ROWS
    assert len(payload['rows']) == MAX_RESULT_ROWS
    assert payload['rows'][-1] == [MAX_RESULT_ROWS - 1]
    conn.cursor.assert_any_call(CommenterSSCursor)
    conn.timeout_cursor.execute.assert_any_call('SET SESSION sql_select_limit = %s', (MAX_RESULT_ROWS,))


def test_event_payload_structure(instance_basic):
    mock_conn, _ = _make_mock_conn(rows=[(42,)], description=[('count',)])

    with patch.object(MySql, 'event_platform_event') as mock_epe:
        _setup_and_run(instance_basic, mock_conn=mock_conn)

    calls = _get_do_event_calls(mock_epe)
    assert len(calls) == 1
    payload = json.loads(calls[0].args[0])
    assert payload['config_id'] == 'test-config-123'
    assert payload['db_type'] == 'mysql'
    assert payload['db_host'] == 'mysql.test'
    assert payload['db_name'] == 'test_db'
    assert payload['monitor_id'] == 1
    assert payload['status'] == 'success'
    assert payload['columns'] == ['count']
    assert payload['rows'] == [[42]]
    assert payload['row_count'] == 1
    assert payload['error'] is None
    assert payload['entity']['schema'] == 'test_db'


def test_custom_sql_select_fields_in_payload(instance_basic):
    query = deepcopy(BASE_QUERY)
    query['custom_sql_select_fields'] = {'metric_config_id': 42, 'entity_id': 'entity-123'}

    with patch.object(MySql, 'event_platform_event') as mock_epe:
        _setup_and_run(instance_basic, queries=[query])

    payload = json.loads(_get_do_event_calls(mock_epe)[0].args[0])
    assert payload['custom_sql_select_fields'] == {'metric_config_id': 42, 'entity_id': 'entity-123'}


def test_tags_include_monitor_config_and_db_type(aggregator, instance_basic):
    _setup_and_run(instance_basic)

    metric = aggregator.metrics('dd.mysql.data_observability.query_executions')[0]
    assert 'monitor_id:1' in metric.tags
    assert 'config_id:test-config-123' in metric.tags
    assert 'db_type:mysql' in metric.tags
    assert 'status:success' in metric.tags


def test_per_query_interval_tracking(aggregator, instance_basic, monkeypatch):
    current_time = [1_000.0]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, _ = _make_mock_conn()
    check = _create_check(instance_basic)
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()
    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 1

    aggregator.reset()
    current_time[0] += BASE_QUERY['interval_seconds'] - 1
    check.data_observability.run_job()
    assert not aggregator.metrics('dd.mysql.data_observability.query_executions')

    current_time[0] += 1
    check.data_observability.run_job()
    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 1


def test_failed_query_updates_last_execution(aggregator, instance_basic):
    mock_conn, cursor = _make_mock_conn()
    cursor.execute.side_effect = [None, pymysql.err.ProgrammingError('syntax error')]
    check = _create_check(instance_basic)
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()
    assert check.data_observability._scheduled_queries[0].last_execution > 0

    aggregator.reset()
    check.data_observability.run_job()
    assert not aggregator.metrics('dd.mysql.data_observability.query_executions')


def _make_cron_check(instance_basic, queries=None, *, window_seconds=None, monkeypatch=None):
    if window_seconds is not None:
        assert monkeypatch is not None
        monkeypatch.setattr('datadog_checks.mysql.data_observability.CRON_STARTUP_LOOKBACK_SECONDS', window_seconds)
    return _create_check(instance_basic, queries=queries or [deepcopy(CRON_QUERY)])


def test_schedule_query_does_not_fire_before_tick(instance_basic, monkeypatch):
    current_time = [float(_BASE_EPOCH)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, cursor = _make_mock_conn()
    check = _make_cron_check(instance_basic)
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()

    cursor.execute.assert_not_called()


def test_schedule_query_fires_at_cron_tick(instance_basic, aggregator, monkeypatch):
    current_time = [float(_BASE_EPOCH)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, _ = _make_mock_conn()
    check = _make_cron_check(instance_basic)
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()
    current_time[0] = _BASE_EPOCH + 65
    check.data_observability.run_job()

    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 1


def test_first_poll_exactly_at_cron_tick_fires(instance_basic, aggregator, monkeypatch):
    tick_time = float(_BASE_EPOCH + 60)
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: tick_time)
    mock_conn, _ = _make_mock_conn()
    check = _make_cron_check(instance_basic)
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()

    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 1


def test_schedule_takes_precedence_over_interval(instance_basic, aggregator, monkeypatch):
    query = {**deepcopy(CRON_QUERY), 'interval_seconds': 5}
    current_time = [float(_BASE_EPOCH)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, _ = _make_mock_conn()
    check = _create_check(instance_basic, queries=[query])
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()
    current_time[0] += 10
    check.data_observability.run_job()
    assert not aggregator.metrics('dd.mysql.data_observability.query_executions')

    current_time[0] = _BASE_EPOCH + 65
    check.data_observability.run_job()
    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 1


def test_cron_queries_with_same_monitor_id_have_independent_schedulers(instance_basic, monkeypatch):
    queries = [
        {**deepcopy(CRON_QUERY), 'monitor_id': 0, 'query': 'SELECT first_query', 'schedule': '50 * * * *'},
        {**deepcopy(CRON_QUERY), 'monitor_id': 0, 'query': 'SELECT second_query', 'schedule': '51 * * * *'},
    ]
    current_time = [float(_BASE_EPOCH)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    check = _create_check(instance_basic, queries=queries)

    assert check.data_observability._get_due_queries() == []

    current_time[0] = _BASE_EPOCH + 65
    assert [due.query.query for due in check.data_observability._get_due_queries()] == ['SELECT first_query']

    current_time[0] = _BASE_EPOCH + 125
    assert [due.query.query for due in check.data_observability._get_due_queries()] == ['SELECT second_query']


def test_invalid_cron_filtered_at_init(instance_basic, aggregator, caplog):
    bad = {**deepcopy(CRON_QUERY), 'monitor_id': 20, 'schedule': 'not-a-cron'}
    with caplog.at_level(logging.WARNING):
        check = _create_check(instance_basic, queries=[bad, deepcopy(BASE_QUERY)])

    assert {scheduled.query.monitor_id for scheduled in check.data_observability._scheduled_queries} == {1}
    assert any('invalid cron schedule' in record.message for record in caplog.records)

    mock_conn, _ = _make_mock_conn()
    _set_do_conn(check, mock_conn)
    check.data_observability.run_job()
    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 1


def test_missing_schedule_and_interval_filtered_at_init(instance_basic, caplog):
    query = deepcopy(BASE_QUERY)
    query.pop('interval_seconds')
    with caplog.at_level(logging.WARNING):
        check = _create_check(instance_basic, queries=[query])

    assert check.data_observability._scheduled_queries == ()
    assert any('neither schedule nor positive interval_seconds' in record.message for record in caplog.records)


def test_lateness_metric_for_cron(instance_basic, aggregator, monkeypatch):
    current_time = [float(_BASE_EPOCH)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, _ = _make_mock_conn()
    check = _make_cron_check(instance_basic)
    _set_do_conn(check, mock_conn)
    check.data_observability.run_job()
    scheduled_tick = check.data_observability._scheduled_queries[0].scheduler.next_tick

    current_time[0] = _BASE_EPOCH + 180
    check.data_observability.run_job()

    metric = aggregator.metrics('dd.mysql.data_observability.query_fire_lateness_seconds')[0]
    assert abs(metric.value - (current_time[0] - scheduled_tick)) < 5
    assert 'mode:cron' in metric.tags


def test_lateness_metric_for_interval(instance_basic, aggregator, monkeypatch):
    current_time = [1000.0]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, _ = _make_mock_conn()
    check = _create_check(instance_basic)
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()
    first = aggregator.metrics('dd.mysql.data_observability.query_fire_lateness_seconds')[0]
    assert first.value == 0
    assert 'mode:interval' in first.tags

    current_time[0] = 1080.0
    aggregator.reset()
    check.data_observability.run_job()
    second = aggregator.metrics('dd.mysql.data_observability.query_fire_lateness_seconds')[0]
    assert second.value == 20


def test_lateness_clamped_at_zero(instance_basic, aggregator, monkeypatch):
    from datadog_checks.mysql.data_observability import DueQuery

    current_time = [float(_BASE_EPOCH + 65)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, _ = _make_mock_conn()
    check = _make_cron_check(instance_basic)
    _set_do_conn(check, mock_conn)
    scheduled_query = check.data_observability._scheduled_queries[0]

    with patch.object(
        check.data_observability,
        '_get_due_queries',
        return_value=[DueQuery(scheduled_query, current_time[0] + 100)],
    ):
        check.data_observability.run_job()

    metric = aggregator.metrics('dd.mysql.data_observability.query_fire_lateness_seconds')[0]
    assert metric.value == 0


@pytest.mark.parametrize(
    'window_seconds,time_offset,expected_fires',
    [(300, 70, 1), (0, 70, 0), (300, 400, 0)],
    ids=['inside-window', 'disabled', 'outside-window'],
)
def test_cron_startup_lookback(instance_basic, aggregator, monkeypatch, window_seconds, time_offset, expected_fires):
    current_time = [float(_BASE_EPOCH + time_offset)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, _ = _make_mock_conn()
    check = _make_cron_check(instance_basic, window_seconds=window_seconds, monkeypatch=monkeypatch)
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()

    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == expected_fires


def test_cron_startup_lookback_does_not_double_fire(instance_basic, aggregator, monkeypatch):
    current_time = [float(_BASE_EPOCH + 70)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, _ = _make_mock_conn()
    check = _make_cron_check(instance_basic)
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()
    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 1

    current_time[0] += 10
    aggregator.reset()
    check.data_observability.run_job()
    assert not aggregator.metrics('dd.mysql.data_observability.query_executions')


def test_failed_cron_query_advances_scheduler(instance_basic, aggregator, monkeypatch):
    current_time = [float(_BASE_EPOCH + 65)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, cursor = _make_mock_conn()
    cursor.execute.side_effect = [None, pymysql.err.ProgrammingError('missing table')]
    check = _make_cron_check(instance_basic)
    _set_do_conn(check, mock_conn)

    check.data_observability.run_job()
    scheduler = check.data_observability._scheduled_queries[0].scheduler
    next_tick = scheduler.next_tick

    aggregator.reset()
    check.data_observability.run_job()
    assert not aggregator.metrics('dd.mysql.data_observability.query_executions')
    assert scheduler.next_tick == next_tick


def test_cron_query_is_retried_after_connection_failure(instance_basic, aggregator, monkeypatch):
    current_time = [float(_BASE_EPOCH + 65)]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    mock_conn, cursor = _make_mock_conn()
    check = _make_cron_check(instance_basic)
    check.data_observability._get_connection = _mock_do_connections(
        [pymysql.err.OperationalError('Connection refused'), mock_conn]
    )

    with pytest.raises(pymysql.err.OperationalError, match='Connection refused'):
        check.data_observability.run_job()
    assert not aggregator.metrics('dd.mysql.data_observability.query_executions')

    check.data_observability.run_job()

    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 1
    assert [call.args[0] for call in cursor.execute.call_args_list] == ['USE `test_db`', CRON_QUERY['query']]


def test_cron_queries_with_same_monitor_id_are_retried_independently(instance_basic, aggregator, monkeypatch):
    queries = [
        {**deepcopy(CRON_QUERY), 'monitor_id': 0, 'query': 'SELECT first_query'},
        {**deepcopy(CRON_QUERY), 'monitor_id': 0, 'query': 'SELECT second_query'},
    ]
    monkeypatch.setattr(
        'datadog_checks.mysql.data_observability.time.time',
        lambda: float(_BASE_EPOCH + 65),
    )
    mock_conn, cursor = _make_mock_conn()
    check = _create_check(instance_basic, queries=queries)
    check.data_observability._get_connection = _mock_do_connections(
        [pymysql.err.OperationalError('Connection refused'), mock_conn]
    )

    with pytest.raises(pymysql.err.OperationalError, match='Connection refused'):
        check.data_observability.run_job()

    check.data_observability.run_job()

    assert [call.args[0] for call in cursor.execute.call_args_list] == [
        'USE `test_db`',
        'SELECT first_query',
        'SELECT second_query',
    ]
    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 2


@pytest.mark.parametrize('collection_interval', [None, -5, 0])
def test_non_positive_collection_interval_uses_default(instance_basic, collection_interval):
    instance = _make_do_instance(instance_basic, queries=[])
    instance['data_observability']['collection_interval'] = collection_interval

    check = MySql(common.CHECK_NAME, {}, [instance])

    assert check.data_observability._rate_limiter.rate_limit_s == pytest.approx(1 / 10)


def test_emit_failure_metric(instance_basic, aggregator, monkeypatch):
    mock_conn, _ = _make_mock_conn()
    check = _create_check(instance_basic)
    _set_do_conn(check, mock_conn)

    def boom(*args, **kwargs):
        raise json.JSONDecodeError('boom', 'doc', 0)

    monkeypatch.setattr('datadog_checks.mysql.data_observability.json.dumps', boom)
    check.data_observability.run_job()

    failures = aggregator.metrics('dd.mysql.data_observability.emit_failures')
    assert len(failures) == 1
    assert 'exc_class:JSONDecodeError' in failures[0].tags
    assert 'monitor_id:1' in failures[0].tags


def test_cancelled_job_aborts_query_before_execution(instance_basic):
    """Cancelling mid-batch must stop the queries that have not run yet."""
    check = _create_check(instance_basic)
    job = check.data_observability
    conn, cursor = _make_mock_conn()
    job.cancel()

    with pytest.raises(Exception, match='cancelled'):
        job._execute_single_query(conn, job._scheduled_queries[0].query)

    cursor.execute.assert_not_called()


@pytest.mark.parametrize(
    'code,kind', [(3024, 'statement_timeout'), (1969, 'statement_timeout'), (1205, 'lock_timeout'), (1146, 'sql_error')]
)
def test_query_errors_include_sql_and_classification(instance_basic, aggregator, code, kind):
    queries = deepcopy(MULTI_QUERIES)
    queries[0]['query'] = 'SELECT COUNT(*) AS dd_abc_42, SUM(n) AS dd_def_43 FROM orders'
    conn, cursor = _make_mock_conn()
    cursor.execute.side_effect = [None, pymysql.err.OperationalError(code, 'query failed'), None]
    with patch.object(MySql, 'event_platform_event') as events:
        _setup_and_run(instance_basic, queries=queries, mock_conn=conn)
    payloads = [json.loads(c.args[0]) for c in _get_do_event_calls(events)]
    assert len(payloads) == 2
    assert payloads[0]['error_kind'] == kind
    assert payloads[0]['error_code'] == str(code)
    assert payloads[0]['timeout_ms'] == 30000
    assert payloads[0]['columns'] == []
    assert payloads[0]['query'] == queries[0]['query']
    assert payloads[1]['status'] == 'success'
    assert f'error_kind:{kind}' in aggregator.metrics('dd.mysql.data_observability.query_errors')[0].tags


def _run_attempts(check, monkeypatch, attempts):
    """Run the job once per (elapsed seconds, connection or error) attempt and return the event payloads."""
    current_time = [1000.0]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    check.data_observability._get_connection = _mock_do_connections([outcome for _, outcome in attempts])
    with patch.object(MySql, 'event_platform_event') as events:
        for elapsed, outcome in attempts:
            current_time[0] = 1000.0 + elapsed
            if isinstance(outcome, Exception):
                with pytest.raises(type(outcome)):
                    check.data_observability.run_job()
            else:
                check.data_observability.run_job()
    return [json.loads(c.args[0]) for c in _get_do_event_calls(events)]


def test_unchanged_connection_error_is_reported_once_per_query(instance_basic, aggregator, monkeypatch):
    check = _create_check(instance_basic, queries=deepcopy(MULTI_QUERIES))
    refused = pymysql.err.OperationalError(2003, 'refused')

    payloads = _run_attempts(check, monkeypatch, [(0, refused), (10, refused), (20, refused)])

    assert [p['query'] for p in payloads] == [q['query'] for q in MULTI_QUERIES]
    assert all(p['error_kind'] == 'connection_error' for p in payloads)
    # Every attempt is still counted.
    assert len(aggregator.metrics('dd.mysql.data_observability.query_errors')) == 6


@pytest.mark.parametrize(
    'second_outcome, expected',
    [
        (
            pymysql.err.OperationalError(1045, 'access denied'),
            [('error', '2003'), ('error', '2003'), ('error', '1045'), ('error', '1045')],
        ),
        (None, [('error', '2003'), ('error', '2003'), ('success', None), ('success', None)]),
    ],
    ids=['different_error', 'recovered'],
)
def test_connection_error_is_reported_again_after_a_change(instance_basic, monkeypatch, second_outcome, expected):
    check = _create_check(instance_basic, queries=deepcopy(MULTI_QUERIES))
    refused = pymysql.err.OperationalError(2003, 'refused')
    if second_outcome is None:
        second_outcome, _ = _make_mock_conn()

    payloads = _run_attempts(check, monkeypatch, [(0, refused), (200, second_outcome), (400, refused)])

    assert [(p['status'], p.get('error_code')) for p in payloads] == expected + [('error', '2003'), ('error', '2003')]


def test_one_outage_is_reported_once_per_query_whatever_the_message(instance_basic, monkeypatch):
    current_time = [1000.0]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    check = _create_check(instance_basic, queries=deepcopy(MULTI_QUERIES))
    lost_conn, cursor = _make_mock_conn(open=False)
    cursor.execute.side_effect = [None, pymysql.err.OperationalError(2013, 'Lost connection to MySQL server')]
    attempts = [
        # The first query loses the connection mid-execution and the second is blocked behind it.
        lost_conn,
        # Same code, different phase and message.
        pymysql.err.OperationalError(2013, 'Lost connection to MySQL server during handshake'),
        pymysql.err.OperationalError(2003, "Can't connect to MySQL server (111)"),
        # Same code, different OS error.
        pymysql.err.OperationalError(2003, "Can't connect to MySQL server (99)"),
    ]
    check.data_observability._get_connection = _mock_do_connections(attempts)
    with patch.object(MySql, 'event_platform_event') as events:
        for elapsed in range(len(attempts)):
            current_time[0] = 1000.0 + elapsed * 10
            with pytest.raises(pymysql.err.OperationalError):
                check.data_observability.run_job()

    payloads = [json.loads(c.args[0]) for c in _get_do_event_calls(events)]
    assert [(p['query'], p['error_code']) for p in payloads] == [
        (MULTI_QUERIES[0]['query'], '2013'),
        (MULTI_QUERIES[1]['query'], '2013'),
        (MULTI_QUERIES[0]['query'], '2003'),
        (MULTI_QUERIES[1]['query'], '2003'),
    ]


def test_connection_error_is_reported_again_after_a_failed_send(instance_basic, monkeypatch):
    current_time = [1000.0]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    check = _create_check(instance_basic, queries=deepcopy(MULTI_QUERIES))
    check.data_observability._get_connection = _mock_do_connections(
        [pymysql.err.OperationalError(2003, 'refused'), pymysql.err.OperationalError(2003, 'refused')]
    )
    with patch.object(MySql, 'event_platform_event', side_effect=[RuntimeError('intake'), None, None]) as events:
        for elapsed in (0, 10):
            current_time[0] = 1000.0 + elapsed
            with pytest.raises(pymysql.err.OperationalError):
                check.data_observability.run_job()

    sent = [json.loads(c.args[0])['query'] for c in _get_do_event_calls(events)]
    assert sent == [MULTI_QUERIES[0]['query'], MULTI_QUERIES[1]['query'], MULTI_QUERIES[0]['query']]


@pytest.mark.parametrize(
    'error, code, conn_open',
    [
        (pymysql.err.OperationalError(2013, 'lost connection'), '2013', False),
        (pymysql.err.OperationalError('server closed the connection'), None, False),
        (pymysql.err.OperationalError(1205, 'Lock wait timeout exceeded'), '1205', False),
        # pymysql's error for a socket that is already closed.
        (pymysql.err.InterfaceError(0, ''), None, False),
        # Commands out of sync and proxy-returned disconnect packets can leave conn.open True.
        (pymysql.err.OperationalError(2014, 'Commands out of sync'), '2014', True),
        (pymysql.err.OperationalError(2006, 'MySQL server has gone away'), '2006', True),
    ],
    ids=[
        'connection_code',
        'no_code',
        'lock_timeout_code',
        'closed_socket',
        'out_of_sync_open_socket',
        'proxy_gone_away_open_socket',
    ],
)
def test_lost_connection_reports_failed_and_unstarted_queries(instance_basic, aggregator, error, code, conn_open):
    check = _create_check(instance_basic, queries=deepcopy(MULTI_QUERIES))
    conn, cursor = _make_mock_conn(open=conn_open)
    cursor.execute.side_effect = [None, error]
    _set_do_conn(check, conn)
    with patch.object(MySql, 'event_platform_event') as events:
        with pytest.raises(type(error)):
            check.data_observability.run_job()
    assert not check._connection_manager.has_connection('data-observability')
    conn.close.assert_called_once()
    payloads = [json.loads(c.args[0]) for c in _get_do_event_calls(events)]
    assert [p['error'].startswith('Query not executed:') for p in payloads] == [False, True]
    assert all(p['error_kind'] == 'connection_error' for p in payloads)
    assert all(p['error_code'] == code for p in payloads)
    assert len(aggregator.metrics('dd.mysql.data_observability.query_executions')) == 1
    recovered, recovered_cursor = _make_mock_conn()
    _set_do_conn(check, recovered)
    check.data_observability.run_job()
    assert [c.args[0] for c in recovered_cursor.execute.call_args_list] == [
        'USE `test_db`',
        MULTI_QUERIES[0]['query'],
        MULTI_QUERIES[1]['query'],
    ]


def test_transparent_reconnect_resets_session_state(instance_basic, monkeypatch):
    """When the connection manager silently replaces a dead connection, DO must re-apply USE and timeout."""
    current_time = [1000.0]
    monkeypatch.setattr('datadog_checks.mysql.data_observability.time.time', lambda: current_time[0])
    first_conn, first_cursor = _make_mock_conn()
    second_conn, second_cursor = _make_mock_conn()
    check = _create_check(instance_basic)
    check.data_observability._get_connection = _mock_do_connections([first_conn, second_conn])

    check.data_observability.run_job()
    current_time[0] += BASE_QUERY['interval_seconds']
    check.data_observability.run_job()

    assert [c.args[0] for c in first_cursor.execute.call_args_list] == ['USE `test_db`', BASE_QUERY['query']]
    assert [c.args[0] for c in second_cursor.execute.call_args_list] == ['USE `test_db`', BASE_QUERY['query']]
    assert _timeout_calls(second_conn) == [call('SET SESSION max_execution_time = %s', (30_000,))]
    second_conn.timeout_cursor.execute.assert_any_call('SET SESSION sql_select_limit = %s', (MAX_RESULT_ROWS,))
