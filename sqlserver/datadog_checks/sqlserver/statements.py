# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import binascii
import copy
import math
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from cachetools import TTLCache
from lxml import etree as ET

from datadog_checks.base import is_affirmative
from datadog_checks.base.utils.common import ensure_unicode, to_native_string
from datadog_checks.base.utils.db.sql import compute_sql_signature
from datadog_checks.base.utils.db.statement_metrics import StatementMetrics
from datadog_checks.base.utils.db.utils import (
    DBMAsyncJob,
    RateLimitingTTLCache,
    default_json_event_encoding,
    obfuscate_sql_with_metadata,
)
from datadog_checks.base.utils.serialization import json
from datadog_checks.base.utils.tracking import tracked_method
from datadog_checks.sqlserver.config import SQLServerConfig
from datadog_checks.sqlserver.const import STATIC_INFO_ENGINE_EDITION, STATIC_INFO_VERSION
from datadog_checks.sqlserver.utils import (
    append_agent_service_comment,
    is_azure_sql_database,
    needs_comment_recovery,
    raise_if_cancelled,
)

if TYPE_CHECKING:
    from datadog_checks.sqlserver import SQLServer

DEFAULT_COLLECTION_INTERVAL = 60

SQL_SERVER_QUERY_METRICS_COLUMNS = [
    "execution_count",
    "total_worker_time",
    "total_physical_reads",
    "total_logical_writes",
    "total_logical_reads",
    "total_clr_time",
    "total_elapsed_time",
    "total_rows",
    "total_dop",
    "total_grant_kb",
    "total_used_grant_kb",
    "total_ideal_grant_kb",
    "total_reserved_threads",
    "total_used_threads",
    "total_columnstore_segment_reads",
    "total_columnstore_segment_skips",
    "total_spills",
]

STATEMENT_METRICS_QUERY = """\
with qstats as (
    select
        qs.query_hash,
        qs.query_plan_hash,
        qs.last_execution_time,
        qs.last_elapsed_time,
        CONCAT(
            CONVERT(VARCHAR(64), CONVERT(binary(64), qs.plan_handle), 1),
            CONVERT(VARCHAR(10), CONVERT(varbinary(4), qs.statement_start_offset), 1),
            CONVERT(VARCHAR(10), CONVERT(varbinary(4), qs.statement_end_offset), 1)) as plan_handle_and_offsets,
           (select value from sys.dm_exec_plan_attributes(qs.plan_handle) where attribute = 'dbid') as dbid,
           eps.object_id as sproc_object_id,
           {query_metrics_columns}
    from sys.dm_exec_query_stats qs
    left join sys.dm_exec_procedure_stats eps ON eps.plan_handle = qs.plan_handle
),
qstats_aggr as (
    select
        query_hash,
        query_plan_hash,
        CAST(qs.dbid as int) as dbid,
        D.name as database_name,
        max(plan_handle_and_offsets) as plan_handle_and_offsets,
        max(last_execution_time) as last_execution_time,
        max(last_elapsed_time) as last_elapsed_time,
        sproc_object_id,
        {query_metrics_column_sums}
    from qstats qs
    left join sys.databases D on qs.dbid = D.database_id
    group by query_hash, query_plan_hash, qs.dbid, D.name, sproc_object_id
),
qstats_aggr_split as (
    select TOP {limit}
        convert(varbinary(64), convert(binary(64), substring(plan_handle_and_offsets, 1, 64), 1)) as plan_handle,
        convert(int, convert(varbinary(10), substring(plan_handle_and_offsets, 64+1, 10), 1)) as statement_start_offset,
        convert(int, convert(varbinary(10), substring(plan_handle_and_offsets, 64+11, 10), 1)) as statement_end_offset,
        *
    from qstats_aggr
    where DATEADD(ms, last_elapsed_time / 1000, last_execution_time) > dateadd(second, -?, getdate())
)
select
    SUBSTRING(text, (statement_start_offset / 2) + 1,
    ((CASE statement_end_offset
        WHEN -1 THEN DATALENGTH(text)
        ELSE statement_end_offset END
            - statement_start_offset) / 2) + 1) AS statement_text,
    SUBSTRING(qt.text, 1, {proc_char_limit}) as text,
    encrypted as is_encrypted,
    OBJECT_SCHEMA_NAME(s.sproc_object_id, s.dbid) as schema_name,
    OBJECT_NAME(s.sproc_object_id, s.dbid) as procedure_name,
    s.* from qstats_aggr_split s
    cross apply sys.dm_exec_sql_text(s.plan_handle) qt
"""

# This query is an optimized version of the statement metrics query
# which removes the additional database aggregate dimension
STATEMENT_METRICS_QUERY_NO_AGGREGATES = """\
with qstats_aggr as (
    select TOP {limit}
        qs.query_hash,
        qs.query_plan_hash,
        max(CONCAT(
            CONVERT(VARCHAR(64), CONVERT(binary(64), qs.plan_handle), 1),
            CONVERT(VARCHAR(10), CONVERT(varbinary(4), qs.statement_start_offset), 1),
            CONVERT(VARCHAR(10), CONVERT(varbinary(4), qs.statement_end_offset), 1))) as plan_handle_and_offsets,
        eps.object_id as sproc_object_id,
        {query_metrics_column_sums}
        from sys.dm_exec_query_stats qs
        left join sys.dm_exec_procedure_stats eps ON eps.plan_handle = qs.plan_handle
        where qs.last_execution_time > dateadd(second, -?, {current_time_function}())
        group by qs.query_hash, qs.query_plan_hash, eps.object_id
),
qstats_aggr_split as (select
    convert(varbinary(64), convert(binary(64), substring(plan_handle_and_offsets, 1, 64), 1)) as plan_handle,
    convert(int, convert(varbinary(10), substring(plan_handle_and_offsets, 64+1, 10), 1)) as statement_start_offset,
    convert(int, convert(varbinary(10), substring(plan_handle_and_offsets, 64+11, 10), 1)) as statement_end_offset,
    * from qstats_aggr
)
select
    SUBSTRING(text, (statement_start_offset / 2) + 1,
        ((CASE statement_end_offset
        WHEN -1 THEN DATALENGTH(text)
        ELSE statement_end_offset
    END - statement_start_offset) / 2) + 1) AS statement_text,
    SUBSTRING(qt.text, 1, {proc_char_limit}) as text,
    encrypted as is_encrypted,
    {database_name_column}
    s.* from qstats_aggr_split s
    cross apply sys.dm_exec_sql_text(s.plan_handle) qt
"""

# Azure SQL Database stamps the DMVs in UTC regardless of the database time zone, so this query filters on UTC.
STATEMENT_METRICS_QUERY_AZURE_SQL_DATABASE = """\
with qstats as (
    select
        qs.query_hash,
        qs.query_plan_hash,
        qs.last_execution_time,
        qs.last_elapsed_time,
        CONCAT(
            CONVERT(VARCHAR(64), CONVERT(binary(64), qs.plan_handle), 1),
            CONVERT(VARCHAR(10), CONVERT(varbinary(4), qs.statement_start_offset), 1),
            CONVERT(VARCHAR(10), CONVERT(varbinary(4), qs.statement_end_offset), 1)) as plan_handle_and_offsets,
           (select value from sys.dm_exec_plan_attributes(qs.plan_handle) where attribute = 'dbid') as dbid,
           eps.object_id as sproc_object_id,
           {query_metrics_columns}
    from sys.dm_exec_query_stats qs
    left join sys.dm_exec_procedure_stats eps ON eps.plan_handle = qs.plan_handle
),
qstats_aggr as (
    select
        query_hash,
        query_plan_hash,
        CAST(qs.dbid as int) as dbid,
        DB_NAME(CAST(qs.dbid as int)) as database_name,
        max(plan_handle_and_offsets) as plan_handle_and_offsets,
        max(last_execution_time) as last_execution_time,
        max(last_elapsed_time) as last_elapsed_time,
        sproc_object_id,
        {query_metrics_column_sums}
    from qstats qs
    group by query_hash, query_plan_hash, qs.dbid, sproc_object_id
),
qstats_aggr_split as (
    select TOP {limit}
        convert(varbinary(64), convert(binary(64), substring(plan_handle_and_offsets, 1, 64), 1)) as plan_handle,
        convert(int, convert(varbinary(10), substring(plan_handle_and_offsets, 64+1, 10), 1)) as statement_start_offset,
        convert(int, convert(varbinary(10), substring(plan_handle_and_offsets, 64+11, 10), 1)) as statement_end_offset,
        *
    from qstats_aggr
    where DATEADD(ms, last_elapsed_time / 1000, last_execution_time) > dateadd(second, -?, getutcdate())
)
select
    SUBSTRING(text, (statement_start_offset / 2) + 1,
    ((CASE statement_end_offset
        WHEN -1 THEN DATALENGTH(text)
        ELSE statement_end_offset END
            - statement_start_offset) / 2) + 1) AS statement_text,
    SUBSTRING(qt.text, 1, {proc_char_limit}) as text,
    encrypted as is_encrypted,
    OBJECT_SCHEMA_NAME(s.sproc_object_id, s.dbid) as schema_name,
    OBJECT_NAME(s.sproc_object_id, s.dbid) as procedure_name,
    s.* from qstats_aggr_split s
    cross apply sys.dm_exec_sql_text(s.plan_handle) qt
"""

PLAN_LOOKUP_QUERY = """\
select query_plan, encrypted as is_encrypted
from sys.dm_exec_text_query_plan(CONVERT(varbinary(max), ?, 1), ?, ?)
"""


def _row_key(row):
    """
    :param row: a normalized row from STATEMENT_METRICS_QUERY
    :return: a tuple uniquely identifying this row
    """
    return (row.get('database_name'), row['query_signature'], row['query_hash'], row.get('procedure_name'))


def _plan_row_key(row):
    """
    Key at the grain of the collection query's counters. The query omits idle `query_plan_hash` groups, so
    differencing a sum across plans would report a returning plan's lifetime totals.
    """
    return _row_key(row) + (row['query_plan_hash'],)


def _sum_rows_by_row_key(rows, metric_columns):
    rows_by_key = {}
    for row in rows:
        key = _row_key(row)
        if key not in rows_by_key:
            rows_by_key[key] = row
            continue
        merged = rows_by_key[key]
        for column in metric_columns:
            merged[column] += row[column]
    return list(rows_by_key.values())


XML_PLAN_OBFUSCATION_ATTRS = frozenset(
    {
        "StatementText",
        "ConstValue",
        "ScalarString",
        "ParameterCompiledValue",
        "ParameterRuntimeValue",
    }
)


def agent_check_getter(self):
    return self._check


def _hash_to_hex(hash):
    return to_native_string(binascii.hexlify(hash))


def obfuscate_xml_plan(raw_plan, obfuscator_options=None):
    """
    Obfuscates SQL text & Parameters from the provided SQL Server XML Plan
    Also strips unnecessary whitespace
    """
    parser = ET.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
    tree = ET.fromstring(raw_plan, parser=parser)
    for e in tree.iter():
        if e.text:
            e.text = e.text.strip()
        if e.tail:
            e.tail = e.tail.strip()
        for k in XML_PLAN_OBFUSCATION_ATTRS:
            val = e.attrib.get(k, None)
            if val:
                statement = obfuscate_sql_with_metadata(val, obfuscator_options, replace_null_character=True)
                e.attrib[k] = ensure_unicode(statement['query'])
    return to_native_string(ET.tostring(tree, encoding="UTF-8"))


def build_plan_events(
    check: SQLServer,
    config: SQLServerConfig,
    *,
    raw_plan: str | None,
    plan: dict,
    instance: str | None,
    db: dict,
    metadata: dict,
    sqlserver: dict,
    tags: list[str],
    collect_raw: bool,
    log_context: str,
    on_obfuscation_error: Callable[[Exception], None],
    collection_errors: Sequence[dict] = (),
    raw_db: dict | None = None,
) -> list[dict]:
    """
    The plan event of a plan, and before it its raw copy (`rqp`) when `collect_raw` is set, as they're sent: the plan
    event schema shared by every plan source.

    The event's `db.plan` holds the obfuscated `raw_plan`, then the `plan` fields, then the collection errors: a failed
    obfuscation, reported to `on_obfuscation_error` and logged with `log_context`, followed by `collection_errors`.
    The event's `db` holds `instance`, `db.plan`, the `db` fields and `metadata`. The raw copy has the raw plan and
    the `raw_db` fields, and both events get the raw plan's signature.
    """
    obfuscated_plan = None
    errors = []
    try:
        if raw_plan:
            obfuscated_plan = obfuscate_xml_plan(raw_plan, config.obfuscator_options)
    except Exception as e:
        context = "{} err=[{}]".format(log_context, e)
        if config.log_unobfuscated_plans:
            check.log.warning("Failed to obfuscate plan=[%s] | %s", repr(raw_plan), context)
        else:
            check.log.debug("Failed to obfuscate plan | %s", context)
        errors.append({'code': "obfuscate_xml_plan_error", 'message': str(e)})
        on_obfuscation_error(e)
    errors.extend(collection_errors)
    plan_event = {
        "host": check.reported_hostname,
        "database_instance": check.database_identifier,
        "ddagentversion": check.agent_version,
        "ddsource": "sqlserver",
        "ddtags": ",".join(tags),
        "timestamp": time.time() * 1000,
        "dbm_type": "plan",
        "cloud_metadata": check.cloud_metadata,
        'sqlserver_version': check.static_info_cache.get(STATIC_INFO_VERSION, ""),
        'sqlserver_engine_edition': check.static_info_cache.get(STATIC_INFO_ENGINE_EDITION, ""),
        'service': config.service,
        "db": {
            "instance": instance,
            "plan": {"definition": obfuscated_plan, **plan, "collection_errors": errors if errors else None},
            **db,
            "metadata": metadata,
        },
        'sqlserver': sqlserver,
    }
    if not collect_raw:
        return [plan_event]
    raw_plan_event = copy.deepcopy(plan_event)
    raw_plan_event["dbm_type"] = "rqp"  # raw query plan
    raw_plan_event["db"]["plan"]["definition"] = raw_plan
    raw_plan_event["db"].update(raw_db or {})
    if raw_plan:
        # add the raw signature to the event so we can use it to look up the raw plan.
        # query_plan_hash only identifies the plan shape, so hash the raw plan content instead.
        raw_plan_signature = compute_sql_signature(raw_plan)
        raw_plan_event["db"]["plan"]["raw_signature"] = raw_plan_signature
        plan_event["db"]["plan"]["raw_signature"] = raw_plan_signature
    return [raw_plan_event, plan_event]


class SqlserverStatementMetrics(DBMAsyncJob):
    """Collects query metrics and plans"""

    def __init__(self, check, config: SQLServerConfig):
        # do not emit any dd.internal metrics for DBM specific check code
        self.log = check.log
        self._config = config
        collection_interval = float(
            self._config.statement_metrics_config.get('collection_interval', DEFAULT_COLLECTION_INTERVAL)
        )
        if collection_interval <= 0:
            collection_interval = DEFAULT_COLLECTION_INTERVAL
        self.collection_interval = collection_interval
        super(SqlserverStatementMetrics, self).__init__(
            check,
            run_sync=is_affirmative(self._config.statement_metrics_config.get('run_sync', False)),
            enabled=is_affirmative(self._config.statement_metrics_config.get('enabled', True)),
            expected_db_exceptions=(),
            min_collection_interval=self._config.min_collection_interval,
            dbms=check.dbms,
            rate_limit=1 / float(collection_interval),
            job_name="query-metrics",
            shutdown_callback=self._close_db_conn,
        )
        self.disable_secondary_tags = is_affirmative(
            self._config.statement_metrics_config.get('disable_secondary_tags', False)
        )
        self.dm_exec_query_stats_row_limit = int(
            self._config.statement_metrics_config.get('dm_exec_query_stats_row_limit', 10000)
        )
        self.enforce_collection_interval_deadline = is_affirmative(
            self._config.statement_metrics_config.get('enforce_collection_interval_deadline', True)
        )
        self._state = StatementMetrics()
        self._init_caches()
        self._conn_key_prefix = "dbm-"
        self._statement_metrics_query = None
        self._last_stats_query_time = None
        self._max_query_metrics = self._config.statement_metrics_config.get("max_queries", 250)

        self._collect_execution_plans = is_affirmative(self._config.statement_metrics_config.get('collect_plans', True))
        self._collect_raw_query_statement = self._config.collect_raw_query_statement.get("enabled", False)
        obfuscator_options = json.loads(self._config.obfuscator_options)
        self._collect_comments = bool(
            obfuscator_options.get('return_json_metadata') and obfuscator_options.get('collect_comments')
        )

    def _init_caches(self):
        # full_statement_text_cache: limit the ingestion rate of full statement text events per query_signature
        self._full_statement_text_cache = TTLCache(
            maxsize=self._check.instance.get('full_statement_text_cache_max_size', 10000),
            ttl=60 * 60 / self._check.instance.get('full_statement_text_samples_per_hour_per_query', 1),
        )

        # seen_plans_ratelimiter: limit the ingestion rate per unique plan.
        # plans, we only really need them once per hour
        self._seen_plans_ratelimiter = RateLimitingTTLCache(
            # assuming ~100 bytes per entry (query & plan signature, key hash, 4 pointers (ordered dict), expiry time)
            # total size: 10k * 100 = 1 Mb
            maxsize=int(self._check.instance.get('seen_samples_cache_maxsize', 10000)),
            ttl=60 * 60 / int(self._check.instance.get('samples_per_hour_per_query', 4)),
        )

    def shutdown(self) -> None:
        self._check = None

    def _close_db_conn(self):
        pass

    def _get_available_query_metrics_columns(self, cursor, all_expected_columns):
        cursor.execute("select top 0 * from sys.dm_exec_query_stats")
        all_columns = {i[0] for i in cursor.description}
        available_columns = [c for c in all_expected_columns if c in all_columns]
        missing_columns = set(all_expected_columns) - set(available_columns)
        if missing_columns:
            self.log.debug(
                "missing the following expected query metrics columns from dm_exec_query_stats: %s", missing_columns
            )
        self.log.debug("found available sys.dm_exec_query_stats columns: %s", available_columns)
        return available_columns

    def _get_statement_metrics_query_cached(self, cursor):
        if self._statement_metrics_query:
            return self._statement_metrics_query
        available_columns = self._get_available_query_metrics_columns(cursor, SQL_SERVER_QUERY_METRICS_COLUMNS)

        engine_edition = self._check.static_info_cache.get(STATIC_INFO_ENGINE_EDITION, "")
        database_name_column = ""
        current_time_function = "getdate"
        if self.disable_secondary_tags:
            # If disable_secondary_tags is enabled, we need to use the query without aggregates
            statements_query = STATEMENT_METRICS_QUERY_NO_AGGREGATES
            if is_azure_sql_database(engine_edition):
                # This query does not group by database, so elsewhere a row can span several. Azure SQL Database
                # connects to one, so DB_NAME() names it. Keep it argument-less: resolving a dbid needs
                # sys.dm_exec_plan_attributes, admin-only on the Basic/S0/S1 tiers this setting works around.
                database_name_column = "DB_NAME() as database_name,"
                # Azure SQL Database stamps the DMVs in UTC regardless of the database time zone
                current_time_function = "getutcdate"
        elif is_azure_sql_database(engine_edition):
            # If the database is Azure SQL Database, we need to use the Azure SQL Database specific query
            statements_query = STATEMENT_METRICS_QUERY_AZURE_SQL_DATABASE
        else:
            # Otherwise, we use the default query
            statements_query = STATEMENT_METRICS_QUERY

        self._statement_metrics_query = statements_query.format(
            query_metrics_columns=', '.join(['qs.{} as {}'.format(col, col) for col in available_columns]),
            query_metrics_column_sums=', '.join(['sum(qs.{}) as {}'.format(c, c) for c in available_columns]),
            limit=self.dm_exec_query_stats_row_limit,
            proc_char_limit=self._config.stored_procedure_characters_limit,
            database_name_column=database_name_column,
            current_time_function=current_time_function,
        )
        return self._statement_metrics_query

    def lookback_window(self):
        return self._config.statement_metrics_config.get('lookback_window', None)

    @tracked_method(agent_check_getter=agent_check_getter, track_result_length=True)
    def _load_raw_query_metrics_rows(self, cursor):
        self.log.debug("collecting sql server statement metrics")
        statement_metrics_query = self._get_statement_metrics_query_cached(cursor)
        now = time.time()
        query_interval = self.collection_interval * 2
        if self.lookback_window():
            query_interval = self.lookback_window()
        if self._last_stats_query_time:
            query_interval = max(query_interval, now - self._last_stats_query_time)
        self._last_stats_query_time = now
        params = (math.ceil(query_interval),)
        self.log.debug("Running query [%s] %s", statement_metrics_query, params)
        cursor.execute(statement_metrics_query, params)
        columns = [i[0] for i in cursor.description]
        # construct row dicts manually as there's no DictCursor for pyodbc
        rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
        self.log.debug("loaded sql server statement metrics len(rows)=%s", len(rows))
        return rows

    def _should_include_query_metrics_row(self, row):
        if 'database_name' not in row:
            # Unaggregated query metrics row without a database name
            return True

        engine_edition = self._check.static_info_cache.get(STATIC_INFO_ENGINE_EDITION, "")
        if is_azure_sql_database(engine_edition):
            configured_database = self._check.instance.get('database')
            if not configured_database or configured_database == 'master':
                # If no database configured or the configured database is master, include all rows
                return True
            if not row['database_name'] or str(row['database_name']).lower() != configured_database.lower():
                # If the row's database name does not match the configured database, exclude the row
                return False

        return True

    def _normalize_queries(self, rows):
        normalized_rows = []

        for row in rows:
            if not self._should_include_query_metrics_row(row):
                continue
            # Attempt to obfuscate SQL statement with metadata
            try:
                statement = obfuscate_sql_with_metadata(
                    row['statement_text'], self._config.obfuscator_options, replace_null_character=True
                )
                metadata = statement['metadata']
                comments = metadata.get('comments', [])

            except Exception as e:
                if self._config.log_unobfuscated_queries:
                    self.log.warning("Failed to obfuscate query=[%s] | err=[%s]", repr(row['statement_text']), e)
                else:
                    self.log.debug("Failed to obfuscate query | err=[%s]", e)
                self._check.count(
                    "dd.sqlserver.statements.error",
                    1,
                    **self._check.debug_stats_kwargs(tags=["error:obfuscate-query-{}".format(type(e))]),
                )
                # If we can't obfuscate the query, give up.
                continue

            # Extract obfuscated statement and update row fields
            obfuscated_statement = statement['query']
            query_signature = compute_sql_signature(obfuscated_statement)

            procedure_signature = None
            procedure_content = None
            row['is_proc'] = bool(row.get('procedure_name'))
            has_sproc_context = row['is_proc'] or bool(row.get('sproc_object_id'))
            needs_procedure_metadata = has_sproc_context or self.disable_secondary_tags
            should_recover_comments = needs_comment_recovery(row.get('text'), comments)
            if row.get('text') and (needs_procedure_metadata or should_recover_comments):
                try:
                    full_text_statement = obfuscate_sql_with_metadata(
                        row['text'], self._config.obfuscator_options, replace_null_character=True
                    )
                    full_text_comments = full_text_statement['metadata'].get('comments', [])
                    if full_text_comments:
                        comments = list(dict.fromkeys(comments + full_text_comments))
                    if needs_procedure_metadata:
                        procedure_content = full_text_statement['query']
                        procedure_signature = compute_sql_signature(full_text_statement['query'])
                        if not row.get('procedure_name'):
                            procedures = full_text_statement['metadata'].get('procedures')
                            if procedures:
                                row['procedure_name'] = procedures[0].lower()
                                row['is_proc'] = True
                except Exception as e:
                    if needs_procedure_metadata:
                        procedure_signature = '__procedure_obfuscation_error__'
                        procedure_content = '__procedure_obfuscation_error__'
                    if self._config.log_unobfuscated_queries:
                        self.log.warning("Failed to obfuscate query text=[%s] | err=[%s]", repr(row['text']), e)
                    else:
                        self.log.debug(
                            "Failed to obfuscate query text for query_signature=[%s] | err=[%s]", query_signature, e
                        )
                    if needs_procedure_metadata:
                        self._check.count(
                            "dd.sqlserver.statements.error",
                            1,
                            **self._check.debug_stats_kwargs(tags=["error:obfuscate-sproc-{}".format(type(e))]),
                        )
                    # If we can't obfuscate the full text, keep the row using the obfuscated statement text.

            if procedure_content:
                row['procedure_text'] = procedure_content

            if procedure_signature:
                row['procedure_signature'] = procedure_signature

            if row.get('procedure_name') and row.get('schema_name'):
                # convert to lowercase for backward compatibility
                row['procedure_name'] = f"{row['schema_name']}.{row['procedure_name']}".lower()

            if self._collect_comments:
                comments = append_agent_service_comment(comments, row.get('text'))

            row['dd_comments'] = comments
            row['text'] = obfuscated_statement
            row['query_signature'] = query_signature
            row['query_hash'] = _hash_to_hex(row['query_hash'])
            row['query_plan_hash'] = _hash_to_hex(row['query_plan_hash'])
            row['plan_handle'] = _hash_to_hex(row['plan_handle'])

            row['dd_tables'] = metadata.get('tables', None)
            row['dd_commands'] = metadata.get('commands', None)

            normalized_rows.append(row)
        return normalized_rows

    def _collect_metrics_rows(self, cursor):
        rows = self._load_raw_query_metrics_rows(cursor)
        rows = self._normalize_queries(rows)
        if not rows:
            return []
        metric_columns = [c for c in rows[0].keys() if c.startswith("total_") or c == 'execution_count']
        rows = self._state.compute_derivative_rows(rows, metric_columns, key=_plan_row_key)
        return _sum_rows_by_row_key(rows, metric_columns)

    @staticmethod
    def _to_metrics_payload_row(row):
        row = dict(row.items())
        # remove the statement_text field, so we do not forward deobfuscated text
        # to the backend
        if 'statement_text' in row:
            del row['statement_text']
        # we're already able to link to the procedure via procedure_name and procedure_signature so we don't need
        # the text in metrics payloads
        if 'procedure_text' in row:
            del row['procedure_text']
        return row

    def _to_metrics_payload(self, rows, max_queries):
        # sort by total_elapsed_time and return the top max_queries
        rows = sorted(rows, key=lambda i: i['total_elapsed_time'], reverse=True)
        rows = rows[:max_queries]
        return {
            'host': self._check.reported_hostname,
            "database_instance": self._check.database_identifier,
            'timestamp': time.time() * 1000,
            'min_collection_interval': self.collection_interval,
            'tags': self._check.tag_manager.get_tags(),
            'kind': 'query_metrics',
            'cloud_metadata': self._check.cloud_metadata,
            'sqlserver_rows': [self._to_metrics_payload_row(r) for r in rows],
            'sqlserver_version': self._check.static_info_cache.get(STATIC_INFO_VERSION, ""),
            'sqlserver_engine_edition': self._check.static_info_cache.get(STATIC_INFO_ENGINE_EDITION, ""),
            'ddagentversion': self._check.agent_version,
            'service': self._config.service,
        }

    @tracked_method(agent_check_getter=agent_check_getter)
    def collect_statement_metrics_and_plans(self):
        """
        Collects statement metrics and plans.
        :return:
        """
        raise_if_cancelled(self._cancel_event)

        plans_submitted = 0
        deadline = time.time() + self.collection_interval

        # re-use the check's conn module, but set extra_key=dbm- to ensure we get our own
        # raw connection. adodbapi and pyodbc modules are thread safe, but connections are not.
        with self._check.connection.open_managed_default_connection(self._conn_key_prefix):
            with self._check.connection.get_managed_cursor(self._conn_key_prefix) as cursor:
                rows = self._collect_metrics_rows(cursor)
                if not rows:
                    return
                for event in self._rows_to_fqt_events(rows):
                    self._check.database_monitoring_query_sample(json.dumps(event, default=default_json_event_encoding))
                payload = self._to_metrics_payload(rows, self._max_query_metrics)
                self._check.database_monitoring_query_metrics(json.dumps(payload, default=default_json_event_encoding))
                if self._collect_execution_plans:
                    for event in self._collect_plans(rows, cursor, deadline):
                        self._check.database_monitoring_query_sample(
                            json.dumps(event, default=default_json_event_encoding)
                        )
                        plans_submitted += 1

        self._check.count(
            "dd.sqlserver.statements.plans_submitted.count", plans_submitted, **self._check.debug_stats_kwargs()
        )
        self._check.gauge(
            "dd.sqlserver.statements.seen_plans_cache.len",
            len(self._seen_plans_ratelimiter),
            **self._check.debug_stats_kwargs(),
        )
        self._check.gauge(
            "dd.sqlserver.statements.fqt_cache.len",
            len(self._full_statement_text_cache),
            **self._check.debug_stats_kwargs(),
        )

    def _rows_to_fqt_events(self, rows):
        for row in rows:
            query_cache_key = _row_key(row)
            if query_cache_key in self._full_statement_text_cache:
                continue
            self._full_statement_text_cache[query_cache_key] = True
            tags = self._check.tag_manager.get_tags()
            if 'database_name' in row:
                tags += ["db:{}".format(row['database_name'])]
            yield {
                "timestamp": time.time() * 1000,
                "host": self._check.reported_hostname,
                "database_instance": self._check.database_identifier,
                "ddagentversion": self._check.agent_version,
                "ddsource": "sqlserver",
                "ddtags": ",".join(tags),
                "dbm_type": "fqt",
                'service': self._config.service,
                "db": {
                    "instance": row.get('database_name', None),
                    "query_signature": row['query_signature'],
                    "procedure_signature": row.get('procedure_signature', None),
                    "statement": row['text'],
                    "metadata": {
                        "tables": row['dd_tables'],
                        "commands": row['dd_commands'],
                        "comments": row.get('dd_comments', None),
                    },
                },
                'sqlserver': {
                    'query_hash': row['query_hash'],
                    'query_plan_hash': row['query_plan_hash'],
                },
            }

    def run_job(self):
        self.collect_statement_metrics_and_plans()

    @tracked_method(agent_check_getter=agent_check_getter)
    def _load_plan(self, plan_handle, cursor, statement_start_offset=0, statement_end_offset=-1):
        self.log.debug(
            "collecting plan. plan_handle=%s statement_start_offset=%s statement_end_offset=%s",
            plan_handle,
            statement_start_offset,
            statement_end_offset,
        )
        params = ("0x" + plan_handle, statement_start_offset, statement_end_offset)
        self.log.debug("Running query [%s] %s", PLAN_LOOKUP_QUERY, params)
        cursor.execute(PLAN_LOOKUP_QUERY, params)
        result = cursor.fetchone()
        if not result:
            self.log.debug("failed to loan plan, it must have just been expired out of the plan cache")
            return None, None
        raw_plan, is_plan_encrypted = result
        if not raw_plan:
            self.log.debug("plan was null in the plan cache")
        return raw_plan, is_plan_encrypted

    @tracked_method(agent_check_getter=agent_check_getter)
    def _collect_plans(self, rows, cursor, deadline):
        attempted_plan_keys = set()
        for row in rows:
            if self.enforce_collection_interval_deadline and time.time() > deadline:
                self.log.debug("ending plan collection early because check deadline has been exceeded")
                self._check.count("dd.sqlserver.statements.deadline_exceeded", 1, **self._check.debug_stats_kwargs())
                return
            plan_key = (row['query_signature'], row['query_hash'], row['query_plan_hash'])
            # for stored procedures, we only want to look up plans for the entire procedure
            # not every query that is executed within the proc. In order to accomplish this,
            # we use the plan handle
            if row['is_proc'] or row['is_encrypted']:
                plan_key = row['plan_handle']
                statement_start_offset, statement_end_offset = 0, -1
            else:
                statement_start_offset = (
                    0 if row.get('statement_start_offset') is None else row['statement_start_offset']
                )
                statement_end_offset = -1 if row.get('statement_end_offset') is None else row['statement_end_offset']
            # Skip duplicates in this pass without suppressing failed keys in later passes.
            if (
                plan_key in attempted_plan_keys
                or plan_key in self._seen_plans_ratelimiter
                or len(self._seen_plans_ratelimiter) >= self._seen_plans_ratelimiter.maxsize
            ):
                continue
            attempted_plan_keys.add(plan_key)
            raise_if_cancelled(self._cancel_event)
            try:
                raw_plan, is_plan_encrypted = self._load_plan(
                    row['plan_handle'], cursor, statement_start_offset, statement_end_offset
                )
            except Exception as e:
                # A connection closed during cancellation may surface as a database error.
                raise_if_cancelled(self._cancel_event)
                self.log.debug("Failed to load plan. plan_handle=%s error=%s", row['plan_handle'], e)
                error_tags = ["error:load-plan-{}".format(type(e))]
                self._check.count("dd.sqlserver.statements.error", 1, **self._check.debug_stats_kwargs(tags=error_tags))
                continue
            if self._seen_plans_ratelimiter.acquire(plan_key):
                # Do not submit plan events if no plan is available and it isn't encrypted, a collection error.
                # This avoids sending empty plan events when a plan is not available in the cache.
                if not raw_plan and not is_plan_encrypted:
                    continue
                tags = self._check.tag_manager.get_tags()
                # for stored procedures, we want to send the plan
                # events with the full procedure text, not the text
                # for the individual statement encapsulated within the proc
                text_key = 'text'
                if row['is_proc']:
                    text_key = 'procedure_text'
                query_signature = row['query_signature']
                # for procedure plans, it only makes sense to send the
                # procedure_signature
                if row['is_proc']:
                    query_signature = None
                if 'database_name' in row:
                    tags += ["db:{}".format(row['database_name'])]
                yield from build_plan_events(
                    self._check,
                    self._config,
                    raw_plan=raw_plan,
                    plan={"signature": row['query_plan_hash']},
                    instance=row.get("database_name", None),
                    db={
                        "query_signature": query_signature,
                        "procedure_signature": row.get('procedure_signature', None),
                        "procedure_name": row.get('procedure_name', None),
                        "statement": row.get(text_key),
                    },
                    metadata={
                        "tables": row['dd_tables'],
                        "commands": row['dd_commands'],
                        "comments": row['dd_comments'],
                    },
                    sqlserver={
                        "is_plan_encrypted": is_plan_encrypted,
                        "is_statement_encrypted": row['is_encrypted'],
                        'query_hash': row['query_hash'],
                        'query_plan_hash': row['query_plan_hash'],
                        'plan_handle': row['plan_handle'],
                        'execution_count': row.get('execution_count', None),
                        'total_elapsed_time': row.get('total_elapsed_time', None),
                    },
                    tags=tags,
                    collect_raw=self._collect_raw_query_statement,
                    log_context=(
                        "query_signature=[{0}] query_hash=[{1}] query_plan_hash=[{2}] plan_handle=[{3}]"
                    ).format(row['query_signature'], row['query_hash'], row['query_plan_hash'], row['plan_handle']),
                    on_obfuscation_error=self._count_plan_obfuscation_error,
                    collection_errors=(
                        [{'code': "plan_encrypted", 'message': "cannot collect encrypted plan"}]
                        if is_plan_encrypted
                        else []
                    ),
                )

    def _count_plan_obfuscation_error(self, error: Exception) -> None:
        self._check.count(
            "dd.sqlserver.statements.error",
            1,
            **self._check.debug_stats_kwargs(tags=["error:obfuscate-xml-plan-{}".format(type(error))]),
        )
