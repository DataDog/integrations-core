# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import contextlib
import json
from collections.abc import Iterator
from datetime import datetime
from typing import Callable, Optional

import pytest

from datadog_checks.sqlserver import SQLServer
from datadog_checks.sqlserver.const import STATIC_INFO_MAJOR_VERSION, STATIC_INFO_YEAR
from datadog_checks.sqlserver.queries import INDEX_QUERY_PRE_2017
from datadog_checks.sqlserver.schemas import SQLServerSchemaCollector, SQLServerTableCollector

from . import common

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures('dd_environment')]

SCHEMA_DATABASE = 'datadog_test_schemas'


@pytest.fixture
def dbm_instance(instance_docker):
    instance_docker['database'] = SCHEMA_DATABASE
    instance_docker['dbm'] = True
    instance_docker['min_collection_interval'] = 0.1
    instance_docker['query_samples'] = {'enabled': False}
    instance_docker['query_activity'] = {'enabled': False}
    instance_docker['query_metrics'] = {'enabled': False}
    instance_docker['collect_resources'] = {'enabled': False, 'run_sync': True}
    instance_docker['collect_settings'] = {'enabled': False, 'run_sync': True}
    instance_docker['collect_schemas'] = {'enabled': True, 'run_sync': True}
    return instance_docker


@pytest.fixture(scope="function")
def integration_check() -> Callable[[dict, Optional[dict]], SQLServer]:
    checks = []

    def _check(instance: dict, init_config: dict = None):
        nonlocal checks
        c = SQLServer(common.CHECK_NAME, init_config or {}, [instance])
        c.static_info_cache[STATIC_INFO_MAJOR_VERSION] = common.SQLSERVER_MAJOR_VERSION
        c.static_info_cache[STATIC_INFO_YEAR] = common.SQLSERVER_YEAR
        checks.append(c)
        return c

    yield _check

    for c in checks:
        c.cancel()


def create_schema_collector(check: SQLServer) -> SQLServerSchemaCollector:
    return check.sql_metadata._schema_collector


@contextlib.contextmanager
def open_tables_query(collector: SQLServerSchemaCollector) -> Iterator[tuple[SQLServerTableCollector, object]]:
    """Opens the schema database and starts the tables query, yielding the table collector and its cursor."""
    tables = collector._object_collectors[0]
    # The listed database carries its compatibility level, which picks the query form.
    [database] = [database for database in collector._get_databases() if database["name"] == SCHEMA_DATABASE]
    with collector._open_database(database) as session:
        opened = []
        open_cursor = session.open_cursor

        @contextlib.contextmanager
        def capture_cursor():
            with open_cursor() as cursor:
                opened.append(cursor)
                yield cursor

        session.open_cursor = capture_cursor
        with tables._open_rows(session, database):
            yield tables, opened[0]


def test_get_cursor(dbm_instance, integration_check):
    check = integration_check(dbm_instance)
    collector = create_schema_collector(check)

    with open_tables_query(collector) as (tables, cursor):
        assert cursor is not None
        schemas = []
        rows = cursor.fetchall_dict()
        for row in rows:
            schemas.append(row['schema_name'])

        assert set(schemas) == {
            'test_schema',
        }


def test_tables(dbm_instance, integration_check):
    check = integration_check(dbm_instance)
    collector = create_schema_collector(check)

    with open_tables_query(collector) as (tables, cursor):
        assert cursor is not None
        tables = []
        rows = cursor.fetchall_dict()
        for row in rows:
            if row['table_name']:
                tables.append(row['table_name'])

    assert set(tables) == {'cities', 'Restaurants', 'RestaurantReviews', 'landmarks', 'index_coverage', 'key_order'}


@pytest.mark.parametrize("major_version", [common.SQLSERVER_MAJOR_VERSION, 13], ids=["modern", "legacy"])
def test_schema_table_id_matches_sqlserver_object_id(
    dbm_instance: dict, integration_check: Callable[..., SQLServer], major_version: int
):
    check = integration_check(dbm_instance)
    check.static_info_cache[STATIC_INFO_MAJOR_VERSION] = major_version
    collector = create_schema_collector(check)

    with open_tables_query(collector) as (tables, cursor):
        row = next(row for row in cursor.fetchall_dict() if row['table_name'] == 'cities')
        mapped = tables._map_row({"name": SCHEMA_DATABASE}, row)
        cursor.execute("SELECT OBJECT_ID('test_schema.cities') AS table_id")
        expected_id = cursor.fetchone_dict()['table_id']

    assert expected_id is not None
    assert mapped['schemas'][0]['tables'][0]['id'] == str(expected_id)


def test_columns(dbm_instance, integration_check):
    check = integration_check(dbm_instance)
    collector = create_schema_collector(check)

    with open_tables_query(collector) as (tables, cursor):
        assert cursor is not None
        # Assert that at least one row has columns
        rows = cursor.fetchall_dict()
        assert any(row['columns'] for row in rows)
        for row in rows:
            if row['columns']:
                columns = json.loads(row['columns'])
                for column in columns:
                    assert column['name'] is not None
                    assert column['data_type'] is not None
            if row['table_name'] == 'cities':
                columns = json.loads(row['columns'])
                assert columns[0]['name'] is not None
            if row['table_name'] == 'Restaurants':
                _assert_restaurants_column_order(json.loads(row['columns']))


def _column_positions(columns):
    return [(column['name'], column['ordinal_position']) for column in columns]


def _assert_restaurants_column_order(columns):
    # Declaration order is the reverse of alphabetical order, so sorting by name would fail here.
    assert _column_positions(columns) == [('RestaurantName', '1'), ('District', '2'), ('Cuisine', '3')]


@pytest.mark.parametrize("major_version", [common.SQLSERVER_MAJOR_VERSION, 13], ids=["modern", "legacy"])
def test_column_ordinal_position_has_no_gap_after_dropped_column(
    dbm_instance: dict, integration_check: Callable[..., SQLServer], sa_conn, major_version: int
):
    table_name = 'dropped_column'
    with sa_conn.cursor() as cursor:
        cursor.execute('USE {}'.format(SCHEMA_DATABASE))
        cursor.execute('DROP TABLE IF EXISTS test_schema.{}'.format(table_name))
        cursor.execute('CREATE TABLE test_schema.{} (d INT, c INT, b INT, a INT)'.format(table_name))
        cursor.execute('ALTER TABLE test_schema.{} DROP COLUMN c'.format(table_name))

    try:
        check = integration_check(dbm_instance)
        check.static_info_cache[STATIC_INFO_MAJOR_VERSION] = major_version
        collector = create_schema_collector(check)

        with open_tables_query(collector) as (tables, cursor):
            row = next(row for row in cursor.fetchall_dict() if row['table_name'] == table_name)
            mapped = tables._map_row({"name": SCHEMA_DATABASE}, row)

        columns = mapped['schemas'][0]['tables'][0]['columns']
        assert _column_positions(columns) == [('d', '1'), ('b', '2'), ('a', '3')]
    finally:
        with sa_conn.cursor() as cursor:
            cursor.execute('USE {}'.format(SCHEMA_DATABASE))
            cursor.execute('DROP TABLE IF EXISTS test_schema.{}'.format(table_name))


def test_indexes(dbm_instance, integration_check):
    check = integration_check(dbm_instance)
    collector = create_schema_collector(check)

    with open_tables_query(collector) as (tables, cursor):
        assert cursor is not None
        # Assert that at least one row has indexes
        rows = cursor.fetchall_dict()
        assert any(row['indexes'] for row in rows)
        for row in rows:
            if row['indexes']:
                indexes = json.loads(row['indexes'])
                for index in indexes:
                    assert index['name'] is not None
                    assert index['type'] is not None
                    assert index['is_unique'] is not None
                    assert index['is_primary_key'] is not None
                    assert index['is_unique_constraint'] is not None
                    assert index['is_disabled'] is not None
                    assert index['column_names'] is not None
                    assert index['key_columns'] is not None
                    assert index['included_columns'] is not None
            if row['table_name'] == 'cities':
                indexes = json.loads(row['indexes'])
                assert indexes[0]['name'] is not None
            if row['table_name'] == 'index_coverage':
                _assert_include_split({index['name']: index for index in json.loads(row['indexes'])})
            if row['table_name'] == 'key_order':
                _assert_key_order({index['name']: index for index in json.loads(row['indexes'])})


def _assert_include_split(indexes):
    # (c) INCLUDE (a, e) and (c, a) INCLUDE (e) share column_names. The INCLUDE list does not.
    assert indexes['ix_include']['key_columns'] == 'c'
    assert indexes['ix_include']['included_columns'] == 'a,e'
    assert indexes['ix_prefix']['key_columns'] == 'c,a'
    assert indexes['ix_prefix']['included_columns'] == 'e'
    assert indexes['ix_filtered']['filter_definition'] == '([e] IS NOT NULL)'
    assert indexes['ix_include'].get('filter_definition') is None


def _assert_key_order(indexes):
    # PRIMARY KEY CLUSTERED (b, a). key_columns follows key order, not table order.
    assert indexes['pk_key_order']['key_columns'] == 'b,a'
    assert indexes['pk_key_order']['included_columns'] == ''
    # (c DESC, a). The suffix is absent from every other fixture.
    assert indexes['ix_desc']['key_columns'] == 'c DESC,a'
    assert indexes['ix_desc']['included_columns'] == ''


def _legacy_indexes(collector, table_row):
    table_id = str(table_row['table_id'])
    collector._pre_2017_cursor.execute(INDEX_QUERY_PRE_2017.replace("schema_tables.table_id", table_id))
    indexes = {}
    for row in collector._pre_2017_cursor.fetchall_dict():
        lowered = {str(key).lower(): value for key, value in row.items()}
        indexes[lowered['name']] = lowered
    return indexes


def test_collect_schemas(dbm_instance, integration_check):
    check = integration_check(dbm_instance)
    collector = check.sql_metadata._schema_collector

    collector.collect_schemas()


def test_collect_views(aggregator, dbm_instance, integration_check, sa_conn):
    view_name = 'city_names'
    with sa_conn.cursor() as cursor:
        cursor.execute('USE {}'.format(SCHEMA_DATABASE))
        cursor.execute(
            'CREATE OR ALTER VIEW test_schema.{} AS SELECT id, name, population FROM test_schema.cities'.format(
                view_name
            )
        )

    dbm_instance['collect_schemas']['collect_views'] = True
    try:
        check = integration_check(dbm_instance)
        check.sql_metadata.collect_schemas()

        schema, view = next(
            (schema, view)
            for event in aggregator.get_event_platform_events('dbm-metadata')
            if event['kind'] == 'sqlserver_views'
            for database in event['metadata']
            if database['name'] == SCHEMA_DATABASE
            for schema in database['schemas']
            for view in schema['views']
            if view['name'] == view_name
        )

        assert schema['tables'] == []
        assert view['id'].isdigit()
        datetime.fromisoformat(view['create_date'])
        datetime.fromisoformat(view['modify_date'])
        assert 'CREATE' in view['definition'].upper()
        assert view_name in view['definition']
        assert {column['name'] for column in view['columns']} == {'id', 'name', 'population'}
        for column in view['columns']:
            assert set(column) == {'name', 'data_type', 'nullable', 'ordinal_position'} | (
                {'max_length'} if column['data_type'] == 'varchar' else set()
            )
        assert [column['ordinal_position'] for column in view['columns']] == ['1', '2', '3']
    finally:
        with sa_conn.cursor() as cursor:
            cursor.execute('USE {}'.format(SCHEMA_DATABASE))
            cursor.execute('DROP VIEW IF EXISTS test_schema.{}'.format(view_name))


@pytest.mark.parametrize('major_version', [None, 13], ids=['modern', 'pre-2017'])
def test_failed_table_collection_leaves_the_connection_usable_for_views(
    aggregator, dbm_instance, integration_check, sa_conn, major_version
):
    """
    A table row that fails mid-query leaves the rest of the query's rows unread. The views query that runs next on
    the same connection must still succeed, instead of hitting the unread rows.
    """
    view_name = 'city_names_after_failure'
    with sa_conn.cursor() as cursor:
        cursor.execute('USE {}'.format(SCHEMA_DATABASE))
        cursor.execute(
            'CREATE OR ALTER VIEW test_schema.{} AS SELECT id, name FROM test_schema.cities'.format(view_name)
        )

    dbm_instance['collect_schemas']['collect_views'] = True
    try:
        check = integration_check(dbm_instance)
        if major_version is not None:
            check.static_info_cache[STATIC_INFO_MAJOR_VERSION] = major_version
        collector = create_schema_collector(check)
        collector._get_databases = lambda: [
            database for database in type(collector)._get_databases(collector) if database['name'] == SCHEMA_DATABASE
        ]
        tables = collector._object_collectors[0]

        def fail_on_first_table(database, cursor_row):
            raise RuntimeError("table mapping failed")

        tables._map_row = fail_on_first_table

        collector.collect_schemas()

        view_names = [
            view['name']
            for event in aggregator.get_event_platform_events('dbm-metadata')
            if event['kind'] == 'sqlserver_views'
            for database in event['metadata']
            for schema in database['schemas']
            for view in schema['views']
        ]
        assert view_name in view_names
    finally:
        with sa_conn.cursor() as cursor:
            cursor.execute('USE {}'.format(SCHEMA_DATABASE))
            cursor.execute('DROP VIEW IF EXISTS test_schema.{}'.format(view_name))


# Force pre-2017 behavior for testing that collections don't crash
# Note that this test assumes the pre-2017 tables are still present
def test_collect_schemas_pre_2017(dbm_instance, integration_check):
    check = integration_check(dbm_instance)
    check.static_info_cache[STATIC_INFO_MAJOR_VERSION] = 13
    collector = check.sql_metadata._schema_collector

    collector.collect_schemas()


def test_indexes_pre_2017(dbm_instance, integration_check):
    check = integration_check(dbm_instance)
    check.static_info_cache[STATIC_INFO_MAJOR_VERSION] = 13
    collector = create_schema_collector(check)

    with open_tables_query(collector) as (tables, cursor):
        assert tables._is_2016_or_earlier
        rows = {row['table_name']: row for row in cursor.fetchall_dict()}
        _assert_include_split(_legacy_indexes(tables, rows['index_coverage']))
        _assert_key_order(_legacy_indexes(tables, rows['key_order']))


def test_columns_pre_2017(dbm_instance, integration_check):
    check = integration_check(dbm_instance)
    check.static_info_cache[STATIC_INFO_MAJOR_VERSION] = 13
    collector = create_schema_collector(check)

    with open_tables_query(collector) as (tables, cursor):
        assert tables._is_2016_or_earlier
        row = next(row for row in cursor.fetchall_dict() if row['table_name'] == 'Restaurants')
        mapped = tables._map_row({"name": SCHEMA_DATABASE}, row)

    _assert_restaurants_column_order(mapped['schemas'][0]['tables'][0]['columns'])
