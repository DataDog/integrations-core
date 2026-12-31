# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from typing import Any

import mock
import pymysql
import pytest

from datadog_checks.base import AgentCheck
from datadog_checks.base.errors import ConfigurationError
from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.proxysql import ProxysqlCheck
from datadog_checks.proxysql.proxysql import PGSQL_ADDITIONAL_METRICS_MAPPING
from datadog_checks.proxysql.queries import (
    MYSQL_BACKEND_STATUS_QUERY,
    MYSQL_BACKEND_STATUSES,
    PGSQL_BACKEND_STATUS_QUERY,
    PGSQL_BACKEND_STATUSES,
    PGSQL_DETECTION_QUERY,
    STATS_PGSQL_GLOBAL,
)

from .common import create_query_manager, mock_executor
from .conftest import get_check


@pytest.mark.unit
def test_empty_instance(dd_run_check):
    with pytest.raises(ConfigurationError, match='ProxySQL host, port, username and password are needed'):
        dd_run_check(get_check({}))


@pytest.mark.unit
def test_only_host(dd_run_check):
    with pytest.raises(ConfigurationError, match='ProxySQL host, port, username and password are needed'):
        dd_run_check(get_check({'host': 'localhost'}))


@pytest.mark.unit
def test_missing_password(dd_run_check):
    with pytest.raises(ConfigurationError, match='ProxySQL host, port, username and password are needed'):
        dd_run_check(get_check({'host': 'localhost', 'port': 6032, 'username': 'admin'}))


@pytest.mark.unit
def test_wrong_additional_metrics_group(dd_run_check, instance_basic):
    with pytest.raises(
        ConfigurationError,
        match="There is no additional metric group called 'foo' for the ProxySQL integration, it should be one of ",
    ):
        instance_basic['additional_metrics'].append('foo')
        dd_run_check(get_check(instance_basic))


@pytest.mark.parametrize(
    'executor_value, expected_status',
    [
        pytest.param('ONLINE', AgentCheck.OK, id='ONLINE'),
        pytest.param('SHUNNED', AgentCheck.CRITICAL, id='SHUNNED'),
        pytest.param('OFFLINE_SOFT', AgentCheck.WARNING, id='OFFLINE_SOFT'),
        pytest.param('OFFLINE_HARD', AgentCheck.CRITICAL, id='OFFLINE_HARD'),
        pytest.param('SHUNNED_REPLICATION_LAG', AgentCheck.CRITICAL, id='SHUNNED_REPLICATION_LAG'),
    ],
)
@pytest.mark.unit
def test_service_checks_mapping(aggregator, instance_basic, dd_run_check, executor_value, expected_status):
    check = get_check(instance_basic)
    con = mock.MagicMock()
    cursor = mock.MagicMock()
    con.cursor.return_value = cursor
    check.connect = con

    check._query_manager = create_query_manager(
        {
            'name': 'test query',
            'query': 'foo',
            'columns': [
                {
                    'name': 'proxysql.backend.status',
                    'type': 'service_check',
                    'status_map': {
                        'ONLINE': 'OK',
                        'SHUNNED': 'CRITICAL',
                        'OFFLINE_SOFT': 'WARNING',
                        'OFFLINE_HARD': 'CRITICAL',
                        'SHUNNED_REPLICATION_LAG': 'CRITICAL',
                    },
                },
            ],
        },
        executor=mock_executor([[executor_value]]),
    )
    check._query_manager.compile_queries()

    dd_run_check(check)
    aggregator.assert_service_check("proxysql.backend.status", expected_status)


@pytest.mark.unit
def test_config_ok(dd_run_check, instance_basic):
    check = get_check(instance_basic)
    connect_mock, query_executor_mock = mock.MagicMock(), mock.MagicMock()

    check.connect = connect_mock
    check._query_manager.executor = query_executor_mock

    dd_run_check(check)

    connect_mock.assert_called_once()
    assert query_executor_mock.call_count == 2


@pytest.mark.unit
def test_tls_config_ok(dd_run_check, instance_basic_tls):
    with mock.patch('datadog_checks.base.utils.tls.ssl') as ssl:
        with mock.patch('datadog_checks.proxysql.proxysql.pymysql') as pymysql:
            check = get_check(instance_basic_tls)

            # mock TLS context
            tls_context = mock.MagicMock()
            ssl.SSLContext.return_value = tls_context

            # mock query executor
            query_executor_mock = mock.MagicMock()
            check._query_manager.executor = query_executor_mock

            # mock behavior of db
            mock_db = mock.MagicMock()
            mock_db.close.return_value = True
            pymysql.connect.return_value = mock_db

            dd_run_check(check)

            assert check.tls_verify is True
            assert tls_context.check_hostname is True
            assert check._connection is not None


@pytest.mark.unit
def test_tls_verify_false_uses_preferred_mode(dd_run_check, instance_basic):
    with mock.patch('datadog_checks.proxysql.proxysql.pymysql') as pymysql:
        check = get_check(instance_basic)
        check._query_manager.executor = mock.MagicMock()

        mock_db = mock.MagicMock()
        pymysql.connect.return_value = mock_db

        dd_run_check(check)

        connect_kwargs = pymysql.connect.call_args.kwargs
        assert connect_kwargs['ssl'] is None
        assert connect_kwargs['password'] == instance_basic['password']


@pytest.mark.parametrize(
    'extra_config, expected_http_kwargs',
    [
        pytest.param(
            {'validate_hostname': False}, {'tls_validate_hostname': False}, id='legacy validate_hostname param'
        ),
    ],
)
def test_tls_config_legacy(extra_config, expected_http_kwargs, instance_all_metrics):
    instance = instance_all_metrics
    instance.update(extra_config)
    c = ProxysqlCheck('proxysql', {}, [instance])
    c.get_tls_context()  # need to call this for config values to be saved by _tls_context_wrapper
    actual_options = {k: v for k, v in c._tls_context_wrapper.config.items() if k in expected_http_kwargs}
    assert expected_http_kwargs == actual_options


def mock_connection(row: tuple | None = None, error: Exception | None = None) -> mock.MagicMock:
    connection = mock.MagicMock()
    cursor = connection.cursor.return_value
    cursor.execute.side_effect = error
    cursor.fetchone.return_value = row
    return connection


@pytest.mark.parametrize(
    'connection, expected',
    [
        pytest.param(
            mock_connection(
                error=pymysql.err.OperationalError(
                    1045, 'ProxySQL Admin Error: no such table: stats_pgsql_connection_pool'
                )
            ),
            False,
            id='missing tables',
        ),
        pytest.param(mock_connection(('0', '0')), False, id='empty tables'),
        pytest.param(mock_connection(('1', '0')), True, id='server configured'),
        pytest.param(mock_connection(('0', '1')), True, id='user configured'),
    ],
)
@pytest.mark.unit
def test_pgsql_detection(instance_basic: dict[str, Any], connection: mock.MagicMock, expected: bool):
    check = get_check(instance_basic)
    check._connection = connection

    assert check.pgsql_configured() is expected
    connection.cursor.return_value.execute.assert_called_once_with(PGSQL_DETECTION_QUERY)


@pytest.mark.unit
def test_pgsql_detection_error_skips_pgsql(caplog: pytest.LogCaptureFixture, instance_basic: dict[str, Any]):
    check = get_check(instance_basic)
    check._connection = mock_connection(error=pymysql.err.OperationalError(2013, 'Lost connection'))

    with caplog.at_level(logging.WARNING):
        assert check.pgsql_configured() is False
    assert 'Could not check whether ProxySQL serves PostgreSQL' in caplog.text


@pytest.mark.parametrize('configured', [True, False], ids=['configured', 'not configured'])
@pytest.mark.unit
def test_pgsql_queries_run_only_when_configured(
    dd_run_check: Callable[..., None], instance_all_metrics: dict[str, Any], configured: bool
):
    check = get_check(instance_all_metrics)
    check.connect = mock.MagicMock()
    check.pgsql_configured = lambda: configured
    executed = []
    check._query_manager.executor = check.pgsql_query_executor.executor = lambda query: executed.append(query) or []

    dd_run_check(check)

    pgsql_queries = [query for query in executed if 'pgsql' in query]
    # stats_pgsql_global, one query per group, and the backend statuses
    assert len(pgsql_queries) == (len(PGSQL_ADDITIONAL_METRICS_MAPPING) + 2 if configured else 0)


@pytest.mark.unit
def test_custom_queries_run_once_with_pgsql(dd_run_check: Callable[..., None], instance_basic: dict[str, Any]):
    custom_query = {'query': 'SELECT 7', 'columns': [{'name': 'custom.value', 'type': 'gauge'}]}
    check = get_check({**instance_basic, 'custom_queries': [custom_query]})
    check.connect = mock.MagicMock()
    check.pgsql_configured = lambda: True
    executed = []
    check._query_manager.executor = check.pgsql_query_executor.executor = lambda query: executed.append(query) or []

    dd_run_check(check)

    assert executed.count('SELECT 7') == 1


@pytest.mark.unit
def test_only_custom_queries_skips_builtin_collection(
    dd_run_check: Callable[..., None], instance_basic: dict[str, Any]
):
    custom_query = {'query': 'SELECT 7', 'columns': [{'name': 'custom.value', 'type': 'gauge'}]}
    check = get_check(
        {
            **instance_basic,
            'additional_metrics': ['connection_pool_metrics'],
            'custom_queries': [custom_query],
            'only_custom_queries': True,
        }
    )
    check.connect = mock.MagicMock()
    check.pgsql_configured = mock.MagicMock(return_value=True)
    executed = []
    check._query_manager.executor = check.pgsql_query_executor.executor = lambda query: executed.append(query) or []

    dd_run_check(check)

    assert executed == ['SELECT 7']
    check.pgsql_configured.assert_not_called()


@pytest.mark.unit
def test_pgsql_global_metrics(
    aggregator: AggregatorStub, dd_run_check: Callable[..., None], instance_basic: dict[str, Any]
):
    check = get_check(instance_basic)
    check.connect = mock.MagicMock()
    check.pgsql_configured = lambda: True
    rows = [
        ('ProxySQL_Uptime', 10),
        ('SQLite3_memory_bytes', 5),
        ('Client_Connections_connected', 7),
        ('Access_Denied_Max_User_Connections', 3),
        ('PgSQL_Thread_Workers', 4),
        ('Servers_table_version', 12),
    ]
    check.pgsql_query_executor.executor = lambda query: rows if query == 'SELECT * FROM stats_pgsql_global' else []
    check._query_manager.executor = lambda query: []

    dd_run_check(check)

    tags = ['application:test', 'proxysql_server:{}'.format(instance_basic['host']), 'proxysql_port:6032']
    aggregator.assert_metric('proxysql.pgsql.client.connections_connected', 7, tags=tags, metric_type=aggregator.GAUGE)
    aggregator.assert_metric(
        'proxysql.pgsql.access_denied.max_user_connections', 3, tags=tags, metric_type=aggregator.RATE
    )
    aggregator.assert_metric('proxysql.pgsql.thread_workers', 4, tags=tags, metric_type=aggregator.GAUGE)
    aggregator.assert_all_metrics_covered()


@pytest.mark.unit
def test_unknown_backend_status(
    aggregator: AggregatorStub,
    caplog: pytest.LogCaptureFixture,
    dd_run_check: Callable[..., None],
    instance_basic: dict[str, Any],
):
    instance_basic['additional_metrics'] = ['connection_pool_metrics']
    check = get_check(instance_basic)
    check.connect = mock.MagicMock()
    check.pgsql_configured = lambda: True
    mysql_rows = [(0, 'db', 3306, 'NEW_STATUS'), (1, 'replica', 3306, 'ONLINE')]
    pgsql_rows = [(0, 'pgdb', 5432, 'SHUNNED_AWS_BGD')]
    check._query_manager.executor = lambda query: mysql_rows if query == MYSQL_BACKEND_STATUS_QUERY else []
    check.pgsql_query_executor.executor = lambda query: pgsql_rows if query == PGSQL_BACKEND_STATUS_QUERY else []

    with caplog.at_level(logging.WARNING):
        dd_run_check(check)

    base_tags = ['application:test', 'proxysql_server:{}'.format(instance_basic['host']), 'proxysql_port:6032']
    backends = [
        ('proxysql.', ['hostgroup:0', 'srv_host:db', 'srv_port:3306'], MYSQL_BACKEND_STATUSES, None),
        ('proxysql.', ['hostgroup:1', 'srv_host:replica', 'srv_port:3306'], MYSQL_BACKEND_STATUSES, 'ONLINE'),
        ('proxysql.pgsql.', ['hostgroup:0', 'srv_host:pgdb', 'srv_port:5432'], PGSQL_BACKEND_STATUSES, None),
    ]
    for prefix, backend_tags, statuses, current_status in backends:
        for status, suffix in statuses.items():
            aggregator.assert_metric(
                '{}backend.status.{}'.format(prefix, suffix),
                int(status == current_status),
                tags=base_tags + backend_tags,
                metric_type=aggregator.GAUGE,
                count=1,
            )
    aggregator.assert_all_metrics_covered()
    assert 'Unknown status NEW_STATUS for backend db:3306 in hostgroup 0' in caplog.text
    assert 'Unknown status SHUNNED_AWS_BGD for backend pgdb:5432 in hostgroup 0' in caplog.text
    assert 'replica' not in caplog.text


@pytest.mark.parametrize(
    'protocol, metric, statuses',
    [
        pytest.param('mysql', 'proxysql.all_backends.count', MYSQL_BACKEND_STATUSES, id='mysql'),
        pytest.param('pgsql', 'proxysql.pgsql.all_backends.count', PGSQL_BACKEND_STATUSES, id='pgsql'),
    ],
)
@pytest.mark.unit
def test_all_backends_counts_every_status(
    aggregator: AggregatorStub,
    dd_run_check: Callable[..., None],
    instance_basic: dict[str, Any],
    protocol: str,
    metric: str,
    statuses: dict[str, str],
):
    instance_basic['additional_metrics'] = ['all_backends_metrics']
    check = get_check(instance_basic)
    check.connect = mock.MagicMock()
    check.pgsql_configured = lambda: True
    table = f'stats_{protocol}_connection_pool'

    with closing(sqlite3.connect(':memory:')) as conn:
        conn.execute(f'CREATE TABLE {table} (hostgroup INT, srv_host VARCHAR, status VARCHAR)')
        # One hostgroup per status, each with a single backend.
        conn.executemany(
            f'INSERT INTO {table} VALUES (?, ?, ?)',
            [(hostgroup, 'db', status) for hostgroup, status in enumerate(statuses)],
        )
        check._query_manager.executor = check.pgsql_query_executor.executor = lambda query: (
            conn.execute(query).fetchall() if table in query else []
        )
        dd_run_check(check)

    base_tags = ['application:test', 'proxysql_server:{}'.format(instance_basic['host']), 'proxysql_port:6032']
    for hostgroup, current_status in enumerate(statuses):
        for status in statuses:
            aggregator.assert_metric(
                metric,
                int(status == current_status),
                tags=base_tags + [f'hostgroup:{hostgroup}', f'status:{status}'],
                count=1,
            )
    aggregator.assert_all_metrics_covered()


@pytest.mark.unit
def test_query_digest_memory_per_protocol(
    aggregator: AggregatorStub, dd_run_check: Callable[..., None], instance_basic: dict[str, Any]
):
    instance_basic['additional_metrics'] = ['memory_metrics']
    check = get_check(instance_basic)
    check.connect = mock.MagicMock()
    check.pgsql_configured = lambda: True
    memory_rows = [('mysql_query_digest_memory', 11), ('pgsql_query_digest_memory', 22)]
    check._query_manager.executor = lambda query: memory_rows if 'stats_memory_metrics' in query else []
    check.pgsql_query_executor.executor = lambda query: memory_rows[1:] if 'stats_memory_metrics' in query else []

    dd_run_check(check)

    aggregator.assert_metric('proxysql.memory.query_digest_memory', 11)
    aggregator.assert_metric('proxysql.pgsql.memory.query_digest_memory', 22)
    aggregator.assert_all_metrics_covered()


# As ProxySQL v3.1.14 creates them; the admin interface is SQLite.
PROXYSQL_3_1_PGSQL_STATS_SCHEMA = [
    "CREATE TABLE stats_pgsql_global (Variable_Name VARCHAR NOT NULL PRIMARY KEY , Variable_Value VARCHAR NOT NULL)",
    "CREATE TABLE stats_pgsql_connection_pool (hostgroup INT , srv_host VARCHAR , srv_port INT , status VARCHAR , "
    "ConnUsed INT , ConnFree INT , ConnOK INT , ConnERR INT , MaxConnUsed INT , Queries INT , Bytes_data_sent INT , "
    "Bytes_data_recv INT , Latency_us INT)",
    "CREATE TABLE stats_pgsql_users (username VARCHAR PRIMARY KEY , frontend_connections INT NOT NULL , "
    "frontend_max_connections INT NOT NULL)",
    "CREATE TABLE stats_pgsql_query_rules (rule_id INTEGER PRIMARY KEY , hits INT NOT NULL)",
    "CREATE TABLE stats_pgsql_commands_counters (Command VARCHAR NOT NULL PRIMARY KEY , Total_Time_us INT NOT NULL , "
    "Total_cnt INT NOT NULL , cnt_100us INT NOT NULL , cnt_500us INT NOT NULL , cnt_1ms INT NOT NULL , "
    "cnt_5ms INT NOT NULL , cnt_10ms INT NOT NULL , cnt_50ms INT NOT NULL , cnt_100ms INT NOT NULL , "
    "cnt_500ms INT NOT NULL , cnt_1s INT NOT NULL , cnt_5s INT NOT NULL , cnt_10s INT NOT NULL , cnt_INFs)",
    "CREATE TABLE stats_memory_metrics (Variable_Name VARCHAR NOT NULL PRIMARY KEY , Variable_Value VARCHAR NOT NULL)",
]


@pytest.mark.parametrize(
    'query',
    [pytest.param(STATS_PGSQL_GLOBAL['query'], id='global'), pytest.param(PGSQL_DETECTION_QUERY, id='detection')]
    + [pytest.param(query['query'], id=group) for group, query in PGSQL_ADDITIONAL_METRICS_MAPPING.items()],
)
@pytest.mark.unit
def test_pgsql_queries_match_proxysql_3_1_schema(query: str):
    with closing(sqlite3.connect(':memory:')) as conn:
        for statement in PROXYSQL_3_1_PGSQL_STATS_SCHEMA:
            conn.execute(statement)
        conn.execute('EXPLAIN ' + query)
