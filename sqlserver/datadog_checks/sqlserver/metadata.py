# (C) Datadog, Inc. 2023-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import time

from datadog_checks.base import is_affirmative
from datadog_checks.base.utils.db.utils import (
    DBMAsyncJob,
    default_json_event_encoding,
)
from datadog_checks.base.utils.serialization import json
from datadog_checks.base.utils.tracking import tracked_method
from datadog_checks.sqlserver.column_statistics import DEFAULT_COLLECTION_INTERVAL as COLUMN_STATISTICS_INTERVAL
from datadog_checks.sqlserver.column_statistics import SqlserverColumnStatisticsCollector
from datadog_checks.sqlserver.config import SQLServerConfig
from datadog_checks.sqlserver.const import (
    DEFAULT_SCHEMAS_COLLECTION_INTERVAL,
    STATIC_INFO_ENGINE_EDITION,
    STATIC_INFO_VERSION,
)
from datadog_checks.sqlserver.schemas import (
    SQLServerObjectCollector,
    SQLServerSchemaCollector,
    SQLServerTableCollector,
    create_schema_collector_config,
)
from datadog_checks.sqlserver.utils import raise_if_cancelled
from datadog_checks.sqlserver.views import SQLServerViewCollector

# default settings collection interval in seconds
DEFAULT_SETTINGS_COLLECTION_INTERVAL = 600

SETTINGS_QUERY = """\
SELECT {columns} FROM sys.configurations
"""

SQL_SERVER_SETTINGS_COLUMNS = [
    "name",
    "value",
    "minimum",
    "maximum",
    "value_in_use",
    "is_dynamic",
    "is_advanced",
]

# some columns use the sql_varient type, which isn't supported
# by most pyodbc drivers, instead we can cast these values to VARCHAR
SQL_COLS_CAST_TYPE = {
    "minimum": "varchar(max)",
    "maximum": "varchar(max)",
    "value_in_use": "varchar(max)",
    "value": "varchar(max)",
}


def agent_check_getter(self):
    return self._check


class SqlserverMetadata(DBMAsyncJob):
    """
    Collects database metadata. Supports:
        1. collection of sqlserver instance settings
        2. schema collection
        3. column statistics collection
    """

    def __init__(self, check, config: SQLServerConfig):
        self.log = check.log
        self._config = config
        # The job also runs for Data Observability, which only uses schema collection, so settings and column statistics
        # stay DBM features.
        self._settings_enabled = self._config.dbm_enabled and is_affirmative(
            self._config.settings_config.get('enabled', True)
        )
        column_statistics_enabled = self._config.dbm_enabled and is_affirmative(
            self._config.column_statistics_config.get('enabled', False)
        )
        self.collection_interval = self._config.settings_config.get(
            'collection_interval', DEFAULT_SETTINGS_COLLECTION_INTERVAL
        )
        self._schema_config = self._config.schema_config
        schema_enabled = is_affirmative(self._schema_config.get('enabled', False))
        self._schema_collection_interval = self._schema_config.get(
            'collection_interval', DEFAULT_SCHEMAS_COLLECTION_INTERVAL
        )
        # Each collection runs on its own interval, so the job runs as often as the most frequent enabled one. An
        # interval of 0 means every run of the job, so it doesn't set the job's rate.
        intervals = [
            interval
            for enabled, interval in (
                (self._settings_enabled, self.collection_interval),
                (schema_enabled, self._schema_collection_interval),
                (
                    column_statistics_enabled,
                    self._config.column_statistics_config.get('collection_interval', COLUMN_STATISTICS_INTERVAL),
                ),
            )
            if enabled and interval > 0
        ]

        super(SqlserverMetadata, self).__init__(
            check,
            run_sync=is_affirmative(self._config.settings_config.get('run_sync', False)),
            enabled=self._settings_enabled or schema_enabled or column_statistics_enabled,
            expected_db_exceptions=(),
            min_collection_interval=self._config.min_collection_interval,
            dbms=check.dbms,
            rate_limit=1 / float(min(intervals, default=self.collection_interval)),
            job_name="database-metadata",
            shutdown_callback=self._close_db_conn,
        )
        self.disable_secondary_tags = is_affirmative(
            self._config.statement_metrics_config.get('disable_secondary_tags', False)
        )
        self._conn_key_prefix = "dbm-metadata-"
        self._settings_query = None
        self._time_since_last_settings_query = 0
        self._max_query_metrics = self._config.statement_metrics_config.get("max_queries", 250)
        self._schema_collector = self._build_schema_collector(check)
        self._column_statistics_collector = (
            SqlserverColumnStatisticsCollector(check, config, self._cancel_event) if column_statistics_enabled else None
        )
        self._last_collection_times: dict[str, float] = {}

    def _build_schema_collector(self, check) -> SQLServerSchemaCollector | None:
        if not self._schema_config.get('enabled', False):
            return None
        config = create_schema_collector_config(check)
        object_collectors: list[SQLServerObjectCollector] = [SQLServerTableCollector(check, config)]
        if self._schema_config.get('collect_views', False):
            object_collectors.append(SQLServerViewCollector(check, config))
        return SQLServerSchemaCollector(check, object_collectors, self._cancel_event)

    def shutdown(self) -> None:
        # The schema and column statistics collectors hold the check, so release them during teardown.
        self._schema_collector = None
        self._column_statistics_collector = None
        self._check = None

    def _close_db_conn(self):
        pass

    def run_job(self):
        self.report_sqlserver_metadata()

    def _get_available_settings_columns(self, cursor, all_expected_columns):
        cursor.execute("select top 0 * from sys.configurations")
        all_columns = {i[0] for i in cursor.description}
        available_columns = [c for c in all_expected_columns if c in all_columns]
        missing_columns = set(all_expected_columns) - set(available_columns)
        if missing_columns:
            self.log.debug(
                "missing the following expected settings columns from sys.configurations: %s", missing_columns
            )
        self.log.debug("found available sys.configurations columns: %s", available_columns)
        return available_columns

    def _get_settings_query_cached(self, cursor):
        if self._settings_query:
            return self._settings_query
        available_columns = self._get_available_settings_columns(cursor, SQL_SERVER_SETTINGS_COLUMNS)
        formatted_columns = []
        for column in available_columns:
            if column in SQL_COLS_CAST_TYPE:
                formatted_columns.append(f"CAST({column} AS {SQL_COLS_CAST_TYPE[column]}) AS {column}")
            else:
                formatted_columns.append(column)
        self._settings_query = SETTINGS_QUERY.format(
            columns=', '.join(formatted_columns),
        )
        return self._settings_query

    @tracked_method(agent_check_getter=agent_check_getter, track_result_length=True)
    def _load_settings_rows(self, cursor):
        self.log.debug("collecting sql server instance settings")
        query = self._get_settings_query_cached(cursor)
        self.log.debug("Running query [%s]", query)
        cursor.execute(query)
        columns = [i[0] for i in cursor.description]
        # construct row dicts manually as there's no DictCursor for pyodbc
        rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
        self.log.debug("loaded sql server settings len(rows)=%s", len(rows))
        return rows

    @tracked_method(agent_check_getter=agent_check_getter)
    def report_sqlserver_metadata(self):
        raise_if_cancelled(self._cancel_event)
        # Each collection measures its interval from the start of the tick it last ran in, which the rate limiter spaces
        # at least a period apart, rather than from whenever the collections before it finished.
        tick = time.time()
        if self._settings_enabled and self._is_due('settings', self.collection_interval, tick):
            self._report_settings()
        self.collect_schemas(tick)
        self.collect_column_statistics(tick)

    def _report_settings(self):
        with self._check.connection.open_managed_default_connection(self._conn_key_prefix):
            with self._check.connection.get_managed_cursor(self._conn_key_prefix) as cursor:
                settings_rows = self._load_settings_rows(cursor)
                event = {
                    "host": self._check.reported_hostname,
                    "database_instance": self._check.database_identifier,
                    "agent_version": self._check.agent_version,
                    "dbms": self._check.dbms,
                    "kind": "sqlserver_configs",
                    "collection_interval": self.collection_interval,
                    'dbms_version': "{},{}".format(
                        self._check.static_info_cache.get(STATIC_INFO_VERSION, ""),
                        self._check.static_info_cache.get(STATIC_INFO_ENGINE_EDITION, ""),
                    ),
                    "tags": self._check.tag_manager.get_tags(include_internal=False, include_db=False),
                    "timestamp": time.time() * 1000,
                    "cloud_metadata": self._check.cloud_metadata,
                    "metadata": settings_rows,
                }
                self._check.database_monitoring_metadata(json.dumps(event, default=default_json_event_encoding))

    def _is_due(self, collection: str, interval: float, tick: float | None = None) -> bool:
        """
        Return whether a collection's interval has passed since the tick it last ran in, and if so, record that it runs
        in this one. Ticks start a period apart, give or take timer jitter, so a tick within a tenth of a period of the
        interval counts: otherwise an interval equal to the period would sometimes skip a tick.
        """
        tick = time.time() if tick is None else tick
        last = self._last_collection_times.get(collection)
        if last is not None and tick - last < interval - self._rate_limiter.period_s / 10:
            return False
        self._last_collection_times[collection] = tick
        return True

    def collect_schemas(self, tick: float | None = None):
        collector = self._schema_collector
        if not collector or not self._is_due('schemas', self._schema_collection_interval, tick):
            return
        raise_if_cancelled(self._cancel_event)
        # A failed run must not stop the job loop, but a cancel still has to end the tick. The collector already
        # logs the error and reports it through its status:error telemetry.
        try:
            collector.collect_schemas()
        except Exception as e:
            raise_if_cancelled(self._cancel_event)
            self.log.debug("Skipped remaining schema collection after error: %s", e)

    def collect_column_statistics(self, tick: float | None = None):
        collector = self._column_statistics_collector
        if not collector or not self._is_due('column_statistics', collector.collection_interval, tick):
            return
        # As with schemas, a failure here must not stop the job loop, but a cancel still has to end the tick.
        try:
            collector.collect()
        except Exception:
            if self._cancel_event.is_set():
                raise
            self.log.exception("Error collecting column statistics")
