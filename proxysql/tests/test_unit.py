# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import sqlite3
from contextlib import closing

import mock
import pytest

from datadog_checks.base import AgentCheck
from datadog_checks.base.errors import ConfigurationError
from datadog_checks.proxysql import ProxysqlCheck
from datadog_checks.proxysql.proxysql import ADDITIONAL_METRICS_MAPPING
from datadog_checks.proxysql.queries import STATS_PGSQL_GLOBAL, pgsql_query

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


@pytest.mark.parametrize('protocol', ['oracle', ['pgsql']], ids=['unknown', 'list'])
@pytest.mark.unit
def test_wrong_protocol(dd_run_check, instance_basic, protocol):
    instance_basic['protocol'] = protocol
    with pytest.raises(ConfigurationError, match="ProxySQL protocol should be one of \\(mysql, pgsql\\)"):
        dd_run_check(get_check(instance_basic))


@pytest.mark.unit
def test_blank_protocol_defaults_to_mysql(instance_basic):
    instance_basic['protocol'] = None
    check = get_check(instance_basic)
    assert check._query_manager.queries[0].query_data['query'] == 'SELECT * FROM stats_mysql_global'
    assert 'protocol:pgsql' not in check.tags


@pytest.mark.parametrize(
    'protocol, expected_prefix, unexpected_prefix',
    [
        pytest.param(None, 'stats_mysql_', 'stats_pgsql_', id='default'),
        pytest.param('mysql', 'stats_mysql_', 'stats_pgsql_', id='mysql'),
        pytest.param('pgsql', 'stats_pgsql_', 'stats_mysql_', id='pgsql'),
    ],
)
@pytest.mark.unit
def test_protocol_selects_stats_tables(
    dd_run_check, instance_all_metrics, protocol, expected_prefix, unexpected_prefix
):
    if protocol:
        instance_all_metrics['protocol'] = protocol
    check = get_check(instance_all_metrics)
    check.connect = mock.MagicMock()
    executed = []
    check._query_manager.executor = lambda query: executed.append(query) or []

    dd_run_check(check)

    assert executed[0] == 'SELECT * FROM {}global'.format(expected_prefix)
    assert any(expected_prefix in query for query in executed[1:])
    assert not any(unexpected_prefix in query for query in executed)
    assert ('protocol:pgsql' in check.tags) == (protocol == 'pgsql')


@pytest.mark.unit
def test_pgsql_global_metrics(aggregator, dd_run_check, instance_basic):
    instance_basic['protocol'] = 'pgsql'
    check = get_check(instance_basic)
    check.connect = mock.MagicMock()
    rows = [
        ('Client_Connections_connected', 7),
        ('Access_Denied_Max_User_Connections', 3),
        ('PgSQL_Thread_Workers', 4),
        ('Servers_table_version', 12),
    ]
    check._query_manager.executor = lambda query: rows if query == 'SELECT * FROM stats_pgsql_global' else []

    dd_run_check(check)

    tags = [
        'application:test',
        'proxysql_server:{}'.format(instance_basic['host']),
        'proxysql_port:6032',
        'protocol:pgsql',
    ]
    aggregator.assert_metric('proxysql.client.connections_connected', 7, tags=tags, metric_type=aggregator.GAUGE)
    aggregator.assert_metric('proxysql.access_denied.max_user_connections', 3, tags=tags, metric_type=aggregator.RATE)
    aggregator.assert_metric('proxysql.pgsql.thread_workers', 4, tags=tags, metric_type=aggregator.GAUGE)
    aggregator.assert_all_metrics_covered()


# Verbatim from ProxySQL v3.0.13 include/ProxySQL_Admin_Tables_Definitions.h; the admin interface is SQLite.
PROXYSQL_3_PGSQL_STATS_SCHEMA = [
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
    [pytest.param(STATS_PGSQL_GLOBAL, id='global')]
    + [pytest.param(pgsql_query(query), id=group) for group, query in ADDITIONAL_METRICS_MAPPING.items()],
)
@pytest.mark.unit
def test_pgsql_queries_match_proxysql_3_schema(query):
    with closing(sqlite3.connect(':memory:')) as conn:
        for statement in PROXYSQL_3_PGSQL_STATS_SCHEMA:
            conn.execute(statement)
        conn.execute('EXPLAIN ' + query['query'])
