# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from uuid import uuid4

import ibm_db
import pytest

from datadog_checks.dev.utils import get_metadata_metrics
from datadog_checks.ibm_db2 import IbmDb2Check
from datadog_checks.ibm_db2.connection import get_connection_data

from . import metrics
from .common import DB2_VERSION

CHECK_ID = 'test:123'

pytestmark = pytest.mark.integration


@pytest.mark.usefixtures('dd_environment')
def test_bad_config(aggregator, instance, dd_run_check):
    instance['port'] = '60000'
    instance["connection_timeout"] = 1
    check = IbmDb2Check('ibm_db2', {}, [instance])
    dd_run_check(check)

    aggregator.assert_service_check(check.SERVICE_CHECK_CONNECT, check.CRITICAL)


@pytest.mark.usefixtures('dd_environment')
def test_buffer_pool_tags(aggregator, instance, dd_run_check):
    check = IbmDb2Check('ibm_db2', {}, [instance])
    dd_run_check(check)

    for metric in metrics.BUFFERPOOL:
        aggregator.assert_metric_has_tag_prefix(metric, 'bufferpool:')
    aggregator.assert_service_check(check.SERVICE_CHECK_CONNECT, count=1, status=check.OK)


@pytest.mark.usefixtures('dd_environment')
def test_table_space_tags(aggregator, instance, dd_run_check):
    check = IbmDb2Check('ibm_db2', {}, [instance])
    dd_run_check(check)

    for metric in metrics.TABLESPACE:
        aggregator.assert_metric_has_tag_prefix(metric, 'tablespace:')
    aggregator.assert_service_check(check.SERVICE_CHECK_CONNECT, count=1, status=check.OK)


@pytest.mark.usefixtures('dd_environment')
def test_table_space_state_change(aggregator, instance, dd_run_check):
    check = IbmDb2Check('ibm_db2', {}, [instance])
    check._metrics._table_space_states['USERSPACE1'] = 'test'
    dd_run_check(check)

    aggregator.assert_event('State of `USERSPACE1` changed from `test` to `NORMAL`.')
    aggregator.assert_service_check(check.SERVICE_CHECK_CONNECT, count=1, status=check.OK)


@pytest.mark.usefixtures('dd_environment')
def test_custom_queries(aggregator, instance, dd_run_check):
    instance['custom_queries'] = [
        {
            'metric_prefix': 'ibm_db2',
            'tags': ['test:ibm_db2'],
            'query': 'SELECT files_closed, tbsp_name FROM TABLE(MON_GET_TABLESPACE(NULL, -1))',
            'columns': [
                {'name': 'tablespace.files_closed', 'type': 'monotonic_count'},
                {'name': 'tablespace', 'type': 'tag'},
            ],
        }
    ]

    check = IbmDb2Check('ibm_db2', {}, [instance])
    # Run the custom queries job inline so its metrics are submitted before the assertions.
    check._custom_metrics._run_sync = True
    dd_run_check(check)

    # There is also `SYSTOOLSPACE` but it seems that takes some time to come up
    table_spaces = ['USERSPACE1', 'TEMPSPACE1', 'SYSCATSPACE']

    for table_space in table_spaces:
        aggregator.assert_metric(
            'ibm_db2.tablespace.files_closed',
            metric_type=3,
            tags=[
                'db:datadog',
                'foo:bar',
                'test:ibm_db2',
                'tablespace:{}'.format(table_space),
                f'database_hostname:{check.reported_hostname}',
                f'database_instance:{check.database_identifier}',
            ],
        )
    aggregator.assert_service_check(check.SERVICE_CHECK_CONNECT, count=1, status=check.OK)


@pytest.mark.usefixtures('dd_environment')
def test_custom_queries_init_config(aggregator, instance, dd_run_check):
    init_config = {
        'global_custom_queries': [
            {
                'metric_prefix': 'ibm_db2',
                'tags': ['test:ibm_db2'],
                'query': 'SELECT files_closed, tbsp_name FROM TABLE(MON_GET_TABLESPACE(NULL, -1))',
                'columns': [
                    {'name': 'tablespace.files_closed', 'type': 'monotonic_count'},
                    {'name': 'tablespace', 'type': 'tag'},
                ],
            }
        ]
    }

    check = IbmDb2Check('ibm_db2', init_config, [instance])
    # Run the custom queries job inline so its metrics are submitted before the assertions.
    check._custom_metrics._run_sync = True
    dd_run_check(check)

    # There is also `SYSTOOLSPACE` but it seems that takes some time to come up
    table_spaces = ['USERSPACE1', 'TEMPSPACE1', 'SYSCATSPACE']

    for table_space in table_spaces:
        aggregator.assert_metric(
            'ibm_db2.tablespace.files_closed',
            metric_type=3,
            tags=[
                'db:datadog',
                'foo:bar',
                'test:ibm_db2',
                'tablespace:{}'.format(table_space),
                f'database_hostname:{check.reported_hostname}',
                f'database_instance:{check.database_identifier}',
            ],
        )
    aggregator.assert_service_check(check.SERVICE_CHECK_CONNECT, count=1, status=check.OK)


@pytest.mark.usefixtures('dd_environment')
def test_metadata(instance, datadog_agent, dd_run_check):
    check = IbmDb2Check('ibm_db2', {}, [instance])
    check.check_id = CHECK_ID

    dd_run_check(check)

    # only major and minor are consistent values
    major, minor = DB2_VERSION.split('.')[:2]

    version_metadata = {
        'version.scheme': 'ibm_db2',
        'version.major': major,
        'version.minor': minor,
    }

    datadog_agent.assert_metadata(CHECK_ID, version_metadata)


@pytest.mark.usefixtures('dd_environment')
@pytest.mark.parametrize('table_enabled', [False, True])
def test_object_metrics(aggregator, instance, dd_run_check, table_enabled: bool):
    if table_enabled:
        instance['table_metrics'] = {'enabled': True}
    check = IbmDb2Check('ibm_db2', {}, [instance])
    conn = check._connection.ensure_connected()
    table = f'DRM_{uuid4().hex[:12].upper()}'
    index = f'{table}_IDX'

    def execute(query: str) -> None:
        ibm_db.free_stmt(ibm_db.exec_immediate(conn, query))

    execute(f'CREATE TABLE {table} (ID INTEGER NOT NULL, PAYLOAD INTEGER)')
    try:
        execute(f'CREATE UNIQUE INDEX {index} ON {table}(ID)')
        execute(f'INSERT INTO {table} VALUES (1, 42), (2, 43)')
        execute(f'SELECT ID FROM {table} WHERE ID = 1')
        execute(f'UPDATE {table} SET ID = 3 WHERE ID = 2')
        execute(f'DELETE FROM {table} WHERE ID = 3')
        execute(f'SELECT PAYLOAD FROM {table} ORDER BY PAYLOAD')
        if table_enabled:
            execute(f"CALL SYSPROC.ADMIN_CMD('RUNSTATS ON TABLE {instance['username'].upper()}.{table}')")
        dd_run_check(check)

        tags = check.tags + [
            f'schema:{instance["username"].upper()}',
            f'table:{table}',
            f'index_schema:{instance["username"].upper()}',
            f'index:{index}',
        ]
        for metric in ('scans', 'only_scans', 'key_updates', 'size'):
            aggregator.assert_metric(f'ibm_db2.index.{metric}', tags=tags)
        table_tags = check.tags + [f'schema:{instance["username"].upper()}', f'table:{table}']
        for metric in ('rows_read', 'rows_inserted', 'rows_updated', 'rows_deleted', 'scans', 'overflow_accesses'):
            if table_enabled:
                aggregator.assert_metric(f'ibm_db2.table.{metric}', tags=table_tags)
            else:
                aggregator.assert_metric(f'ibm_db2.table.{metric}', count=0)
        if table_enabled:
            aggregator.assert_metric('ibm_db2.table.row_count', value=1, tags=table_tags)
            aggregator.assert_metric('ibm_db2.table.size', tags=table_tags)
        else:
            aggregator.assert_metric('ibm_db2.table.row_count', count=0)
            aggregator.assert_metric('ibm_db2.table.size', count=0)
        aggregator.assert_metrics_using_metadata(get_metadata_metrics(), check_submission_type=True)
    finally:
        execute(f'DROP TABLE {table}')
        check.cancel()


@pytest.mark.usefixtures('dd_environment')
def test_object_metrics_with_uncommitted_ddl(aggregator, instance, dd_run_check):
    instance['table_metrics'] = {'enabled': True}
    check = IbmDb2Check('ibm_db2', {}, [instance])
    conn = check._connection.ensure_connected()
    other_conn = ibm_db.connect(
        *get_connection_data(
            instance['db'],
            instance['username'],
            instance['password'],
            instance['host'],
            instance['port'],
            'none',
            None,
            None,
        )
    )
    schema = instance['username'].upper()
    table = f'DRM_{uuid4().hex[:12].upper()}'
    index = f'{table}_IDX'

    def execute(connection, query: str) -> None:
        ibm_db.free_stmt(ibm_db.exec_immediate(connection, query))

    try:
        execute(conn, f'CREATE TABLE {table} (ID INTEGER NOT NULL)')
        execute(conn, f'CREATE UNIQUE INDEX {index} ON {table}(ID)')
        execute(conn, f'INSERT INTO {table} VALUES (1)')
        execute(conn, f'SELECT ID FROM {table} WHERE ID = 1')
        # Db2 waits for locks forever by default. Fail instead of hanging if a query blocks.
        execute(conn, 'SET CURRENT LOCK TIMEOUT 5')

        ibm_db.autocommit(other_conn, ibm_db.SQL_AUTOCOMMIT_OFF)
        execute(other_conn, f'CREATE TABLE {table}_NEW (ID INTEGER NOT NULL PRIMARY KEY)')
        dd_run_check(check)

        table_tags = check.tags + [f'schema:{schema}', f'table:{table}']
        index_tags = table_tags + [f'index_schema:{schema}', f'index:{index}']
        for metric in ('scans', 'size'):
            aggregator.assert_metric(f'ibm_db2.index.{metric}', tags=index_tags)
        for metric in ('rows_read', 'size'):
            aggregator.assert_metric(f'ibm_db2.table.{metric}', tags=table_tags)
    finally:
        ibm_db.rollback(other_conn)
        ibm_db.close(other_conn)
        execute(conn, f'DROP TABLE {table}')
        check.cancel()
