# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock

import psycopg
import pytest

from datadog_checks.postgres import PostgreSql
from datadog_checks.postgres.schemas import PostgresSchemaCollector
from datadog_checks.postgres.version_utils import V11

from .common import HOST

IntegrationCheck = Callable[..., PostgreSql]

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures('dd_environment')]


@pytest.fixture
def dbm_instance(pg_instance: dict[str, Any]) -> dict[str, Any]:
    pg_instance['dbm'] = True
    pg_instance['min_collection_interval'] = 0.1
    pg_instance['query_samples'] = {'enabled': False}
    pg_instance['query_activity'] = {'enabled': False}
    pg_instance['query_metrics'] = {'enabled': False}
    pg_instance['collect_resources'] = {'enabled': False, 'run_sync': True}
    pg_instance['collect_settings'] = {'enabled': False, 'run_sync': True}
    pg_instance['collect_schemas'] = {'enabled': True, 'run_sync': True}
    return pg_instance


def test_get_databases(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    check = integration_check(dbm_instance)
    collector = PostgresSchemaCollector(check)

    databases = collector._get_databases()
    datbase_names = [database['name'] for database in databases]
    assert 'postgres' in datbase_names
    assert 'dogs' in datbase_names
    assert 'dogs_3' in datbase_names
    assert 'nope' not in datbase_names


def test_databases_filters(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['collect_schemas']['exclude_databases'] = ['^dogs$', 'dogs_[345]']
    check = integration_check(dbm_instance)
    collector = PostgresSchemaCollector(check)

    databases = collector._get_databases()
    datbase_names = [database['name'] for database in databases]
    assert 'postgres' in datbase_names
    assert 'dogs' not in datbase_names
    assert 'dogs_3' not in datbase_names
    assert 'dogs_9' in datbase_names
    assert 'nope' not in datbase_names


def test_databases_include_filter(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['collect_schemas']['include_databases'] = ['^dogs_[0-9]$']
    check = integration_check(dbm_instance)
    collector = PostgresSchemaCollector(check)

    databases = collector._get_databases()
    database_names = [database['name'] for database in databases]
    for n in range(10):
        assert f'dogs_{n}' in database_names
    assert 'dogs' not in database_names
    assert 'postgres' not in database_names
    assert 'datadog_test' not in database_names


def test_databases_include_and_exclude_filter(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['collect_schemas']['exclude_databases'] = ['dogs_[345]']
    dbm_instance['collect_schemas']['include_databases'] = ['^dogs_[0-9]$', '^postgres$']
    check = integration_check(dbm_instance)
    collector = PostgresSchemaCollector(check)

    databases = collector._get_databases()
    database_names = [database['name'] for database in databases]
    assert 'postgres' in database_names
    for n in (0, 1, 2, 6, 7, 8, 9):
        assert f'dogs_{n}' in database_names
    for n in (3, 4, 5):
        assert f'dogs_{n}' not in database_names
    assert 'dogs' not in database_names
    assert 'datadog_test' not in database_names


def test_databases_dbstrict(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['dbstrict'] = True
    check = integration_check(dbm_instance)
    collector = PostgresSchemaCollector(check)

    databases = collector._get_databases()
    database_names = [database['name'] for database in databases]
    assert database_names == [dbm_instance['dbname']]


def test_databases_dbstrict_with_autodiscovery(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['dbstrict'] = True
    dbm_instance['database_autodiscovery'] = {'enabled': True, 'include': ['^dogs_[0-9]$']}
    check = integration_check(dbm_instance)
    collector = PostgresSchemaCollector(check)

    with mock.patch.object(check.autodiscovery, 'get_items', return_value=['dogs_3']):
        databases = collector._get_databases()
    database_names = [database['name'] for database in databases]
    assert database_names == ['dogs_3']


def test_get_cursor(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    with collector._get_cursor('datadog_test') as cursor:
        assert cursor is not None
        schemas = []
        for row in cursor:
            schemas.append(row['schema_name'])

        assert set(schemas) == {'datadog', 'hstore', 'public', 'public2'}


def test_schemas_filters(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['collect_schemas']['exclude_schemas'] = ['public', 'rdsadmin_test']
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    with collector._get_cursor('datadog_test') as cursor:
        assert cursor is not None
        schemas = []
        for row in cursor:
            schemas.append(row['schema_name'])

        assert set(schemas) == {'datadog', 'hstore'}


def test_schemas_include_filter(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['collect_schemas']['include_schemas'] = ['^datadog$']
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    with collector._get_cursor('datadog_test') as cursor:
        assert cursor is not None
        schemas = []
        for row in cursor:
            schemas.append(row['schema_name'])

        assert set(schemas) == {'datadog'}


def test_schemas_include_and_exclude_filter(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['collect_schemas']['exclude_schemas'] = ['^hstore$']
    dbm_instance['collect_schemas']['include_schemas'] = ['^datadog$', '^public2$']
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    with collector._get_cursor('datadog_test') as cursor:
        assert cursor is not None
        schemas = []
        for row in cursor:
            schemas.append(row['schema_name'])

        assert set(schemas) == {'datadog', 'public2'}


def test_tables(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    with collector._get_cursor('datadog_test') as cursor:
        assert cursor is not None
        tables = []
        for row in cursor:
            if row['table_name']:
                tables.append(row['table_name'])

    expected_tables = {
        'persons',
        'personsdup1',
        'personsdup2',
        'personsdup3',
        'personsdup4',
        'personsdup5',
        'personsdup6',
        'personsdup7',
        'personsdup8',
        'personsdup9',
        'personsdup10',
        'personsdup11',
        'personsdup12',
        'personsdup13',
        'persons_indexed',
        'pgtable',
        'pg_newtable',
        'cities',
        'sample_foreign_d73a8c',
    }
    if check.version >= V11:
        expected_tables.update({'test_part', 'test_part_no_children', 'test_part_no_activity'})

    assert set(tables) == expected_tables


def test_tables_include_filter(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['collect_schemas']['include_tables'] = ['^persons$']
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    with collector._get_cursor('datadog_test') as cursor:
        assert cursor is not None
        tables = [row['table_name'] for row in cursor if row['table_name']]

    assert set(tables) == {'persons'}


def test_tables_include_and_exclude_filter(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['collect_schemas']['include_tables'] = ['^persons']
    dbm_instance['collect_schemas']['exclude_tables'] = ['^personsdup[1-9]$']
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    with collector._get_cursor('datadog_test') as cursor:
        assert cursor is not None
        tables = [row['table_name'] for row in cursor if row['table_name']]

    expected = {
        'persons',
        'persons_indexed',
        'personsdup10',
        'personsdup11',
        'personsdup12',
        'personsdup13',
    }
    assert set(tables) == expected


def _collect_table(collector: PostgresSchemaCollector, table_name: str) -> dict[str, Any]:
    with collector._get_cursor('datadog_test') as cursor:
        rows = [row for row in cursor if row['table_name'] == table_name]
    assert len(rows) == 1
    database_object = collector._map_row({'name': 'datadog_test'}, rows[0])
    return database_object['schemas'][0]['tables'][0]


@pytest.fixture
def table_without_columns() -> Iterator[str]:
    with psycopg.connect(
        host=HOST, dbname='datadog_test', user='postgres', password='datad0g', autocommit=True
    ) as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS public.no_columns ()')
        conn.execute('GRANT SELECT ON public.no_columns TO datadog')
        try:
            yield 'no_columns'
        finally:
            conn.execute('DROP TABLE IF EXISTS public.no_columns')


@pytest.fixture
def table_with_dropped_column() -> Iterator[str]:
    with psycopg.connect(
        host=HOST, dbname='datadog_test', user='postgres', password='datad0g', autocommit=True
    ) as conn:
        conn.execute('CREATE TABLE public.dropped_column (z_first int, dropped int, m_third int, a_fourth int)')
        try:
            conn.execute('ALTER TABLE public.dropped_column DROP COLUMN dropped')
            conn.execute('ALTER TABLE public.dropped_column ADD COLUMN b_added int')
            conn.execute('GRANT SELECT ON public.dropped_column TO datadog')
            yield 'dropped_column'
        finally:
            conn.execute('DROP TABLE IF EXISTS public.dropped_column')


@pytest.fixture
def table_with_indexes_and_foreign_keys() -> Iterator[str]:
    with psycopg.connect(
        host=HOST, dbname='datadog_test', user='postgres', password='datad0g', autocommit=True
    ) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS public.multi_rel (
                z_col int PRIMARY KEY,
                m_city VARCHAR(255),
                a_city VARCHAR(255),
                CONSTRAINT fk_z_city FOREIGN KEY (m_city) REFERENCES public.cities(city),
                CONSTRAINT fk_a_city FOREIGN KEY (a_city) REFERENCES public.cities(city)
            )
            """
        )
        conn.execute('CREATE INDEX IF NOT EXISTS idx_z_m_city ON public.multi_rel (m_city)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_a_a_city ON public.multi_rel (a_city)')
        conn.execute('GRANT SELECT ON public.multi_rel TO datadog')
        try:
            yield 'multi_rel'
        finally:
            conn.execute('DROP TABLE IF EXISTS public.multi_rel')


def test_table_without_columns(
    dbm_instance: dict[str, Any], integration_check: IntegrationCheck, table_without_columns: str
):
    dbm_instance['collect_schemas']['include_tables'] = [f'^{table_without_columns}$']
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    assert _collect_table(collector, table_without_columns)['columns'] == []


def test_columns_truncated_to_max_columns(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    dbm_instance['collect_schemas']['include_tables'] = ['^persons$']
    dbm_instance['collect_schemas']['max_columns'] = 2
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    columns = _collect_table(collector, 'persons')['columns']

    # persons has 5 columns; the limit keeps the first ones in definition order
    assert [column['name'] for column in columns] == ['personid', 'lastname']
    assert [column['ordinal_position'] for column in columns] == [1, 2]
    assert all(
        set(column.keys()) == {'name', 'data_type', 'nullable', 'default', 'table_id', 'ordinal_position'}
        for column in columns
    )


def test_ordinal_position_is_dense_after_dropped_column(
    dbm_instance: dict[str, Any], integration_check: IntegrationCheck, table_with_dropped_column: str
):
    dbm_instance['collect_schemas']['include_tables'] = [f'^{table_with_dropped_column}$']
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    columns = _collect_table(collector, table_with_dropped_column)['columns']

    assert [(column['name'], column['ordinal_position']) for column in columns] == [
        ('z_first', 1),
        ('m_third', 2),
        ('a_fourth', 3),
        ('b_added', 4),
    ]


def test_table_with_multiple_indexes_and_foreign_keys(
    dbm_instance: dict[str, Any], integration_check: IntegrationCheck, table_with_indexes_and_foreign_keys: str
):
    dbm_instance['collect_schemas']['include_tables'] = [f'^{table_with_indexes_and_foreign_keys}$']
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    table = _collect_table(collector, table_with_indexes_and_foreign_keys)

    assert [column['name'] for column in table['columns']] == ['z_col', 'm_city', 'a_city']
    assert [index['name'] for index in table['indexes']] == ['idx_a_a_city', 'idx_z_m_city', 'multi_rel_pkey']
    assert [fk['name'] for fk in table['foreign_keys']] == ['fk_a_city', 'fk_z_city']


# def test_columns(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
#     check = integration_check(dbm_instance)
#     check.load_version()
#     collector = PostgresSchemaCollector(check)

#     with collector._get_cursor('datadog_test') as cursor:
#         assert cursor is not None
#         # Assert that at least one row has columns
#         assert any(row['columns'] for row in cursor)
#         for row in cursor:
#             if row['columns']:
#                 for column in row['columns']:
#                     assert column['name'] is not None
#                     assert column['data_type'] is not None
#             if row['table_name'] == 'cities':
#                 assert row['columns']
#                 assert row['columns'][0]['name']


# def test_indexes(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
#     check = integration_check(dbm_instance)
#     check.load_version()
#     collector = PostgresSchemaCollector(check)

#     with collector._get_cursor('datadog_test') as cursor:
#         assert cursor is not None
#         # Assert that at least one row has indexes
#         assert any(row['indexes'] for row in cursor)
#         for row in cursor:
#             if row['indexes']:
#                 for index in row['indexes']:
#                     assert index['name'] is not None
#                     assert index['definition'] is not None
#             if row['table_name'] == 'cities':
#                 assert row['indexes']
#                 assert row['indexes'][0]['name']


def test_collect_schemas(dbm_instance: dict[str, Any], integration_check: IntegrationCheck):
    check = integration_check(dbm_instance)
    check.load_version()
    collector = PostgresSchemaCollector(check)

    collector.collect_schemas()
