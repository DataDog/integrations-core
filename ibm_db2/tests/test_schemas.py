# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from collections.abc import Callable, Iterator
from contextlib import ExitStack
from typing import Any, NamedTuple
from uuid import uuid4

import ibm_db
import pytest

from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.ibm_db2 import IbmDb2Check
from datadog_checks.ibm_db2.connection import get_connection_data

from .common import DB2_VERSION

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures('schema_objects')]


class SchemaNames(NamedTuple):
    app: str
    empty: str
    filtered: str
    truncated: str
    short: str


def _execute(connection: Any, statement: str) -> None:
    ibm_db.free_stmt(ibm_db.exec_immediate(connection, statement))


@pytest.fixture(scope='module')
def schema_objects(dd_environment, db2_config: dict) -> Iterator[SchemaNames]:
    # Request dd_environment for setup when needed, then use the shared configuration for either mode.
    config = db2_config
    target, username, password = get_connection_data(
        config['db'], config['username'], config['password'], config['host'], config['port'], 'none', None, None
    )
    suffix = uuid4().hex[:8].upper()
    schemas = SchemaNames(
        app=f'TEST_{suffix}',
        empty=f'EMPTY_{suffix}',
        filtered=f'FILTERED_{suffix}',
        truncated=f'Z_TRUNCATED_{suffix}',
        short=f'S{suffix[:5]}',
    )
    outside = f'A_OUTSIDE_{suffix}'
    events_definition = '(ID INT NOT NULL, TS DATE NOT NULL)'
    if DB2_VERSION != '11.1':
        events_definition += " PARTITION BY RANGE (TS) (STARTING '2026-01-01' ENDING '2026-12-31' EVERY 6 MONTHS)"

    tables = (
        (
            f'{schemas.app}.PARENT',
            "(ID INT NOT NULL PRIMARY KEY, NAME VARCHAR(50) NOT NULL DEFAULT 'x', PRICE DECIMAL(10,2))",
        ),
        (
            f'{schemas.app}.CHILD',
            '(ID INT NOT NULL PRIMARY KEY, PARENT_ID INT, '
            f'CONSTRAINT FK_PARENT FOREIGN KEY (PARENT_ID) REFERENCES {schemas.app}.PARENT (ID) ON DELETE CASCADE)',
        ),
        (f'{schemas.app}.EVENTS', events_definition),
        (f'{schemas.filtered}.HIDDEN', '(ID INT)'),
        (f'{outside}.PARENT', '(ID INT)'),
        (f'{schemas.truncated}.PARENT', '(ID INT)'),
        (f'{schemas.short}.T', '(ID INT)'),
    )
    with ExitStack() as cleanup:
        conn = ibm_db.connect(target, username, password)
        cleanup.callback(ibm_db.close, conn)
        for schema in (*schemas, outside):
            _execute(conn, f'CREATE SCHEMA {schema}')
            cleanup.callback(_execute, conn, f'DROP SCHEMA {schema} RESTRICT')
        for table, definition in tables:
            _execute(conn, f'CREATE TABLE {table} {definition}')
            cleanup.callback(_execute, conn, f'DROP TABLE {table}')
        _execute(conn, f'CREATE INDEX {schemas.app}.IDX_CHILD_PARENT ON {schemas.app}.CHILD (PARENT_ID DESC)')
        yield schemas


def collect_schemas(aggregator, instance, dd_run_check, collect_schemas_config):
    instance['dbm'] = True
    instance['collect_schemas'] = collect_schemas_config
    check = IbmDb2Check('ibm_db2', {}, [instance])
    # Run the schema job inline so its payloads are submitted before the assertions.
    check._schema_collection._run_sync = True
    dd_run_check(check)

    schemas = []
    for event in aggregator.get_event_platform_events('dbm-metadata'):
        if event['kind'] == 'ibm_db2_databases':
            for database in event['metadata']:
                assert database['name'] == 'datadog'
                schemas.extend(database['schemas'])
    return schemas


def test_schema_collection_payload(aggregator, instance, dd_run_check, schema_objects):
    schemas = collect_schemas(
        aggregator, instance, dd_run_check, {'include_schemas': [schema_objects.app, schema_objects.empty]}
    )

    owner = instance['username'].upper()
    assert {'name': schema_objects.empty, 'owner': owner, 'tables': []} in schemas
    tables = {
        table['name']: table for schema in schemas if schema['name'] == schema_objects.app for table in schema['tables']
    }
    assert set(tables) == {'PARENT', 'CHILD', 'EVENTS'}

    parent = tables['PARENT']
    assert parent['type'] == 'TABLE'
    assert parent['owner'] == owner
    assert parent['columns'] == [
        {'name': 'ID', 'data_type': 'INTEGER', 'length': 4, 'scale': 0, 'is_nullable': False, 'default': None},
        {'name': 'NAME', 'data_type': 'VARCHAR', 'length': 50, 'scale': 0, 'is_nullable': False, 'default': "'x'"},
        {'name': 'PRICE', 'data_type': 'DECIMAL', 'length': 10, 'scale': 2, 'is_nullable': True, 'default': None},
    ]
    [primary_key] = parent['indexes']
    assert primary_key['is_primary'] and primary_key['is_unique']
    assert primary_key['columns'] == [{'name': 'ID', 'order': 'ASC'}]

    child_indexes = {index['name']: index for index in tables['CHILD']['indexes']}
    assert child_indexes['IDX_CHILD_PARENT'] == {
        'schema': schema_objects.app,
        'name': 'IDX_CHILD_PARENT',
        'is_unique': False,
        'is_primary': False,
        'index_type': 'REG',
        'columns': [{'name': 'PARENT_ID', 'order': 'DESC'}],
    }
    assert tables['CHILD']['foreign_keys'] == [
        {
            'name': 'FK_PARENT',
            'columns': ['PARENT_ID'],
            'referenced_schema': schema_objects.app,
            'referenced_table': 'PARENT',
            'referenced_columns': ['ID'],
            'delete_rule': 'CASCADE',
            'update_rule': 'NO ACTION',
        }
    ]

    assert 'partition_key' not in parent


@pytest.mark.skipif(DB2_VERSION == '11.1', reason='The TASKANA Db2 image lacks a table partitioning license')
def test_schema_collection_partitions(aggregator, instance, dd_run_check, schema_objects):
    schemas = collect_schemas(
        aggregator,
        instance,
        dd_run_check,
        {'include_schemas': [schema_objects.app], 'include_tables': ['EVENTS']},
    )

    [events] = [table for schema in schemas for table in schema['tables']]
    assert events['partition_key'] == ['TS']
    assert events['num_partitions'] == 2


@pytest.mark.parametrize(
    'collect_schemas_config, expected_tables',
    [
        pytest.param({'exclude_tables': ['CH.*']}, {'PARENT', 'EVENTS'}, id='exclude_tables'),
        pytest.param({'include_tables': ['PARENT']}, {'PARENT'}, id='include_tables'),
        pytest.param({'max_tables': 1}, {'CHILD'}, id='max_tables'),
    ],
)
def test_schema_collection_filters(
    aggregator, instance, dd_run_check, schema_objects, collect_schemas_config, expected_tables
):
    collect_schemas_config = {'include_schemas': [schema_objects.app], **collect_schemas_config}
    schemas = collect_schemas(aggregator, instance, dd_run_check, collect_schemas_config)

    assert {table['name'] for schema in schemas for table in schema['tables']} == expected_tables


def test_schema_collection_exact_include(
    aggregator: AggregatorStub, instance: dict, dd_run_check: Callable, schema_objects: SchemaNames
):
    schemas = collect_schemas(
        aggregator,
        instance,
        dd_run_check,
        {'include_schemas': [f'^{schema_objects.short}$'], 'include_tables': ['^T$']},
    )

    [schema] = schemas
    assert schema['name'] == schema_objects.short
    assert [table['name'] for table in schema['tables']] == ['T']


def test_schema_collection_exact_exclude(
    aggregator: AggregatorStub, instance: dict, dd_run_check: Callable, schema_objects: SchemaNames
):
    schemas = collect_schemas(
        aggregator,
        instance,
        dd_run_check,
        {'include_schemas': [f'^{schema_objects.short}'], 'exclude_schemas': [f'^{schema_objects.short}$']},
    )

    assert schemas == []


def test_schema_collection_max_columns(aggregator, instance, dd_run_check, schema_objects):
    schemas = collect_schemas(
        aggregator,
        instance,
        dd_run_check,
        {'include_schemas': [schema_objects.app], 'include_tables': ['PARENT'], 'max_columns': 2},
    )

    [table] = [table for schema in schemas for table in schema['tables']]
    assert [column['name'] for column in table['columns']] == ['ID', 'NAME']


@pytest.mark.parametrize('exclude_parent', [False, True], ids=['capped-target', 'excluded-target'])
def test_schema_collection_foreign_key_target(
    aggregator: AggregatorStub,
    instance: dict,
    dd_run_check: Callable,
    schema_objects: SchemaNames,
    exclude_parent: bool,
):
    """Keep references to eligible tables even when the cap omits them from the snapshot."""
    schemas = collect_schemas(
        aggregator,
        instance,
        dd_run_check,
        {
            'include_schemas': [schema_objects.app],
            'max_tables': 1,
            'exclude_tables': ['PARENT'] if exclude_parent else [],
        },
    )
    [child] = [table for schema in schemas for table in schema['tables']]
    assert child['name'] == 'CHILD'
    expected = [] if exclude_parent else ['PARENT']
    assert [key['referenced_table'] for key in child['foreign_keys']] == expected


@pytest.mark.parametrize('include_tables, expected_table', [([], 'CHILD'), (['PARENT'], 'PARENT')])
def test_schema_collection_table_budget(
    aggregator: AggregatorStub,
    instance: dict,
    dd_run_check: Callable,
    schema_objects: SchemaNames,
    include_tables: list[str],
    expected_table: str,
):
    """The table limit leaves room for empty schemas without making truncated schemas look empty."""
    schemas = collect_schemas(
        aggregator,
        instance,
        dd_run_check,
        {
            'include_schemas': [
                schema_objects.app,
                schema_objects.empty,
                schema_objects.filtered,
                schema_objects.truncated,
            ],
            'exclude_tables': ['HIDDEN'],
            'include_tables': include_tables,
            'max_tables': 1,
        },
    )
    assert {schema['name'] for schema in schemas if not schema['tables']} == {
        schema_objects.empty,
        schema_objects.filtered,
    }
    assert [(schema['name'], table['name']) for schema in schemas for table in schema['tables']] == [
        (schema_objects.app, expected_table)
    ]


def test_schema_collection_disabled(aggregator: AggregatorStub, instance: dict, dd_run_check: Callable):
    """Disabling schema collection must suppress even empty metadata snapshots."""
    collect_schemas(aggregator, instance, dd_run_check, {'enabled': False})
    assert not any(
        event['kind'] == 'ibm_db2_databases' for event in aggregator.get_event_platform_events('dbm-metadata')
    )
