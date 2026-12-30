# (C) Datadog, Inc. 2025-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, TypedDict

from psycopg.rows import dict_row

if TYPE_CHECKING:
    from datadog_checks.postgres import PostgreSql

from datadog_checks.base.utils.db.schemas import SchemaCollector, SchemaCollectorConfig
from datadog_checks.postgres.filters import regex_exclude_clauses, regex_include_clause
from datadog_checks.postgres.version_utils import V10, V11


class DatabaseInfo(TypedDict):
    description: str
    name: str
    id: str
    encoding: str
    owner: str


# The schema collector sends lists of DatabaseObjects to the agent
# The format is for backwards compatibility with the current backend
class DatabaseObject(TypedDict):
    # Splat of database info
    description: str
    name: str
    id: str
    encoding: str
    owner: str


PG_TABLES_QUERY_V10_PLUS = """
SELECT c.oid                 AS table_id,
       c.relnamespace        AS schema_id,
       c.relname             AS table_name,
       c.relowner :: regrole :: text AS table_owner,
       c.relkind::text       AS relkind,
       t.relname             AS toast_table
FROM   pg_class c
       left join pg_class t
              ON c.reltoastrelid = t.oid
WHERE  c.relkind IN ( 'r', 'p', 'f' )
       AND c.relispartition != 't'
"""

PG_TABLES_QUERY_V9 = """
SELECT c.oid                 AS table_id,
       c.relnamespace        AS schema_id,
       c.relname             AS table_name,
       c.relowner :: regrole :: text AS table_owner,
       c.relkind::text       AS relkind,
       t.relname             AS toast_table
FROM   pg_class c
       left join pg_class t
              ON c.reltoastrelid = t.oid
WHERE  c.relkind IN ( 'r', 'f' )
"""


SCHEMA_QUERY = """
SELECT nsp.oid                 AS schema_id,
       nspname                 AS schema_name,
       nspowner::regrole::text AS schema_owner
FROM   pg_namespace nsp
       LEFT JOIN pg_roles r on nsp.nspowner = r.oid
WHERE  nspname NOT IN ( 'information_schema', 'pg_catalog' )
       AND nspname NOT LIKE 'pg_toast%%'
       AND nspname NOT LIKE 'pg_temp_%%'
"""

COLUMNS_QUERY = """
SELECT attname                          AS name,
       Format_type(atttypid, atttypmod) AS data_type,
       NOT attnotnull                   AS nullable,
       pg_get_expr(adbin, adrelid)      AS default,
       attrelid AS table_id,
       attnum
FROM   pg_attribute
       LEFT JOIN pg_attrdef ad
              ON adrelid = attrelid
                 AND adnum = attnum
WHERE  attnum > 0
       AND NOT attisdropped
"""


PG_INDEXES_QUERY = """
SELECT
    c.relname AS name,
    ix.indrelid AS table_id,
    pg_get_indexdef(c.oid) AS definition,
    ix.indisunique AS is_unique,
    ix.indisexclusion AS is_exclusion,
    ix.indimmediate AS is_immediate,
    ix.indisclustered AS is_clustered,
    ix.indisvalid AS is_valid,
    ix.indcheckxmin AS is_checkxmin,
    ix.indisready AS is_ready,
    ix.indislive AS is_live,
    ix.indisreplident AS is_replident,
    ix.indpred IS NOT NULL AS is_partial
FROM
    pg_index ix
JOIN
    pg_class c
ON
    c.oid = ix.indexrelid
"""


PG_CONSTRAINTS_QUERY = """
SELECT conname                   AS name,
       pg_get_constraintdef(oid) AS definition,
       conrelid AS table_id
FROM   pg_constraint
WHERE  contype = 'f'
"""


PARTITION_KEY_QUERY = """
SELECT relname,
       pg_get_partkeydef(oid) AS partition_key,
       oid AS table_id
FROM   pg_class
"""

NUM_PARTITIONS_QUERY = """
SELECT count(inhrelid :: regclass) AS num_partitions, inhparent as table_id
FROM   pg_inherits
GROUP BY inhparent
"""


class TableObject(TypedDict):
    id: str
    name: str
    relkind: str
    columns: list
    indexes: list
    foreign_keys: list


class SchemaObject(TypedDict):
    id: str
    name: str
    owner: str
    tables: list[TableObject]


class PostgresDatabaseObject(DatabaseObject):
    schemas: list[SchemaObject]


DATABASE_INFORMATION_QUERY = """
SELECT db.oid::text                  AS id,
       datname                       AS NAME,
       pg_encoding_to_char(encoding) AS encoding,
       rolname                       AS owner,
       shobj_description(db.oid, 'pg_database') AS description
FROM   pg_catalog.pg_database db
       JOIN pg_roles a
         ON datdba = a.oid
WHERE  NOT db.datistemplate
"""


def _strip_indentation(query: str) -> str:
    # Only indentation is removed so whitespace within a line, such as in quoted values, is left intact. Newlines are
    # kept so a `--` comment can't swallow the rest of the statement.
    return "\n".join(line.lstrip() for line in query.splitlines())


class PostgresSchemaCollectorConfig(SchemaCollectorConfig):
    max_tables: int
    exclude_databases: list[str]
    include_databases: list[str]
    exclude_schemas: list[str]
    include_schemas: list[str]
    exclude_tables: list[str]
    include_tables: list[str]
    max_columns: int
    max_query_duration: int


class PostgresSchemaCollector(SchemaCollector):
    _check: PostgreSql
    _config: PostgresSchemaCollectorConfig

    def __init__(self, check: PostgreSql):
        config = PostgresSchemaCollectorConfig()
        config.collection_interval = check._config.collect_schemas.collection_interval
        config.max_tables = check._config.collect_schemas.max_tables
        config.exclude_databases = check._config.collect_schemas.exclude_databases
        config.include_databases = check._config.collect_schemas.include_databases
        config.exclude_schemas = check._config.collect_schemas.exclude_schemas
        config.include_schemas = check._config.collect_schemas.include_schemas
        config.exclude_tables = check._config.collect_schemas.exclude_tables
        config.include_tables = check._config.collect_schemas.include_tables
        config.max_columns = int(check._config.collect_schemas.max_columns)
        config.max_query_duration = int(check._config.collect_schemas.max_query_duration)
        super().__init__(check, config)

    @property
    def kind(self):
        return "pg_databases"

    def _get_databases(self):
        query = DATABASE_INFORMATION_QUERY
        params: list[str] = []

        if self._check._config.dbstrict and not self._check.autodiscovery:
            query += " AND datname = %s"
            params.append(self._check._config.dbname)
        else:
            query += regex_exclude_clauses("datname", self._config.exclude_databases)
            params.extend(self._config.exclude_databases)

            query += regex_include_clause("datname", self._config.include_databases)
            params.extend(self._config.include_databases)

            # Autodiscovery trumps exclude and include
            autodiscovery_databases = self._check.autodiscovery.get_items() if self._check.autodiscovery else []
            if autodiscovery_databases:
                in_clause = ", ".join(["%s"] * len(autodiscovery_databases))
                query += f" AND datname IN ({in_clause})"
                params.extend(autodiscovery_databases)

        with self._check._get_main_db() as conn:
            with conn.cursor(row_factory=dict_row) as cursor:
                cursor.execute(_strip_indentation(query), params)
                return [dict(row) for row in cursor.fetchall()]

    @contextlib.contextmanager
    def _get_cursor(self, database_name):
        with self._check.db_pool.get_connection(database_name) as conn:
            with conn.cursor(row_factory=dict_row) as cursor:
                # Explicitly wrap these queries in a transaction so we can set the statement timeout locally
                with conn.transaction():
                    query, params = self.get_rows_query()
                    cursor.execute(f"SET LOCAL statement_timeout = '{self._config.max_query_duration}s';")
                    cursor.execute(_strip_indentation(query), params)
                yield cursor

    def _get_schemas_query(self):
        query = SCHEMA_QUERY
        params: list[str] = []

        query += regex_exclude_clauses("nspname", self._config.exclude_schemas)
        params.extend(self._config.exclude_schemas)

        query += regex_include_clause("nspname", self._config.include_schemas)
        params.extend(self._config.include_schemas)

        if self._check._config.ignore_schemas_owned_by:
            in_clause = ", ".join(["%s"] * len(self._check._config.ignore_schemas_owned_by))
            query += f" AND nspowner :: regrole :: text NOT IN ({in_clause})"
            params.extend(self._check._config.ignore_schemas_owned_by)
        return query, params

    def _get_tables_query(self):
        if self._check.version < V10:
            query = PG_TABLES_QUERY_V9
        else:
            query = PG_TABLES_QUERY_V10_PLUS
        params: list[str] = []

        query += regex_exclude_clauses("c.relname", self._config.exclude_tables)
        params.extend(self._config.exclude_tables)

        query += regex_include_clause("c.relname", self._config.include_tables)
        params.extend(self._config.include_tables)

        return query, params

    def get_rows_query(self):
        schemas_query, schemas_params = self._get_schemas_query()
        tables_query, tables_params = self._get_tables_query()
        columns_query = COLUMNS_QUERY
        indexes_query = PG_INDEXES_QUERY
        constraints_query = PG_CONSTRAINTS_QUERY
        is_at_least_11 = self._check.version >= V11
        partitions_ctes = (
            f"""
            ,
            partition_keys AS (
                SELECT * FROM ( {PARTITION_KEY_QUERY} ) pk
                WHERE pk.table_id IN (SELECT table_id FROM schema_tables)
            ),
            num_partitions AS (
                SELECT * FROM ( {NUM_PARTITIONS_QUERY} ) np
                WHERE np.table_id IN (SELECT table_id FROM schema_tables)
            )
        """
            if is_at_least_11
            else ""
        )
        partition_joins = (
            """
            LEFT JOIN partition_keys ON schema_tables.table_id = partition_keys.table_id
            LEFT JOIN num_partitions ON schema_tables.table_id = num_partitions.table_id
        """
            if is_at_least_11
            else ""
        )
        partition_selects = (
            """
        ,
            partition_keys.partition_key,
            num_partitions.num_partitions
        """
            if is_at_least_11
            else ""
        )
        limit = int(self._config.max_tables or 1_000_000)
        max_columns = int(self._config.max_columns)

        # `attnum` keeps gaps after DROP COLUMN, so `ordinal_position` renumbers the remaining columns to match their
        # `SELECT *` positions. The table filter must stay in the same subquery as ROW_NUMBER(): outside it, Postgres
        # would number the columns of every table before filtering.
        query = f"""
            WITH
            schemas AS(
                {schemas_query}
            ),
            tables AS (
                {tables_query}
            ),
            schema_tables AS (
                SELECT schemas.schema_id, schemas.schema_name, schemas.schema_owner,
                tables.table_id, tables.table_name, tables.table_owner, tables.relkind, tables.toast_table
                FROM schemas
                LEFT JOIN tables ON schemas.schema_id = tables.schema_id
                ORDER BY schemas.schema_name, tables.table_name
                LIMIT {limit}
            ),
            columns AS (
                SELECT table_id, (array_agg(
                    json_build_object(
                        'name', c.name,
                        'data_type', c.data_type,
                        'nullable', c.nullable,
                        'default', c.default,
                        'table_id', c.table_id,
                        'ordinal_position', c.ordinal_position
                    ) ORDER BY c.ordinal_position
                ))[1:{max_columns}] AS columns
                FROM (
                    SELECT fc.*, ROW_NUMBER() OVER (PARTITION BY fc.table_id ORDER BY fc.attnum) AS ordinal_position
                    FROM ( {columns_query} ) fc
                    WHERE fc.table_id IN (SELECT table_id FROM schema_tables)
                ) c
                GROUP BY table_id
            ),
            indexes AS (
                SELECT table_id, array_agg(row_to_json(i) ORDER BY i.name) AS indexes
                FROM ( {indexes_query} ) i
                WHERE i.table_id IN (SELECT table_id FROM schema_tables)
                GROUP BY table_id
            ),
            constraints AS (
                SELECT table_id, array_agg(row_to_json(k) ORDER BY k.name) AS foreign_keys
                FROM ( {constraints_query} ) k
                WHERE k.table_id IN (SELECT table_id FROM schema_tables)
                GROUP BY table_id
            )
            {partitions_ctes}

            SELECT schema_tables.schema_id, schema_tables.schema_name, schema_tables.schema_owner,
            schema_tables.table_id, schema_tables.table_name, schema_tables.table_owner, schema_tables.relkind,
            schema_tables.toast_table,
                columns.columns,
                indexes.indexes,
                constraints.foreign_keys
                {partition_selects}
            FROM schema_tables
                LEFT JOIN columns ON schema_tables.table_id = columns.table_id
                LEFT JOIN indexes ON schema_tables.table_id = indexes.table_id
                LEFT JOIN constraints ON schema_tables.table_id = constraints.table_id
                {partition_joins}
            ;
        """

        return query, schemas_params + tables_params

    def _get_next(self, cursor):
        return cursor.fetchone()

    def _get_all(self, cursor):
        return cursor.fetchall()

    def _map_row(self, database: DatabaseInfo, cursor_row) -> DatabaseObject:
        object = super()._map_row(database, cursor_row)
        # Map the cursor row to the expected schema, and strip out None values
        object["schemas"] = [
            {
                k: v
                for k, v in {
                    "id": str(cursor_row.get("schema_id")),
                    "name": cursor_row.get("schema_name"),
                    "owner": cursor_row.get("schema_owner"),
                    "tables": [
                        {
                            k: v
                            for k, v in {
                                "id": str(cursor_row.get("table_id")),
                                "name": cursor_row.get("table_name"),
                                "owner": cursor_row.get("table_owner"),
                                "columns": cursor_row.get("columns") or [],
                                "indexes": cursor_row.get("indexes") or [],
                                "foreign_keys": cursor_row.get("foreign_keys") or [],
                                "relkind": cursor_row.get("relkind"),
                                "toast_table": cursor_row.get("toast_table"),
                                "num_partitions": cursor_row.get("num_partitions"),
                                "partition_key": cursor_row.get("partition_key"),
                            }.items()
                            if v is not None
                        }
                    ]
                    if cursor_row.get("table_name")
                    else [],
                }.items()
                if v is not None
            }
        ]
        return object
