# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under Simplified BSD License (see LICENSE)
from __future__ import annotations

import contextlib
import copy
import functools
import os
import threading
from collections import defaultdict
from collections.abc import Callable
from time import time
from typing import TYPE_CHECKING

import psycopg
from cachetools import TTLCache

from datadog_checks.base import AgentCheck
from datadog_checks.base.checks.db import DatabaseCheck
from datadog_checks.base.utils.db import QueryExecutor
from datadog_checks.base.utils.db.core import QueryManager
from datadog_checks.base.utils.db.health import HealthEvent, HealthStatus
from datadog_checks.base.utils.db.utils import (
    default_json_event_encoding,
    tracked_query,
)
from datadog_checks.base.utils.db.utils import resolve_db_host as agent_host_resolver
from datadog_checks.base.utils.serialization import json
from datadog_checks.postgres.connection_pool import (
    AWSTokenProvider,
    AzureTokenProvider,
    LRUConnectionPoolManager,
    PostgresConnectionArgs,
    TokenAwareConnection,
    TokenProvider,
)
from datadog_checks.postgres.data_observability import PostgresDataObservability
from datadog_checks.postgres.discovery import PostgresAutodiscovery
from datadog_checks.postgres.health import PostgresHealth
from datadog_checks.postgres.metadata import PostgresMetadata
from datadog_checks.postgres.metrics_cache import PostgresMetricsCache
from datadog_checks.postgres.relationsmanager import (
    DYNAMIC_RELATION_QUERIES,
    INDEX_BLOAT,
    RELATION_METRICS,
    TABLE_BLOAT,
    RelationsManager,
)
from datadog_checks.postgres.statement_samples import PostgresStatementSamples
from datadog_checks.postgres.statements import PostgresStatementMetrics
from datadog_checks.postgres.statements_v2 import PostgresStatementMetricsV2

from .__about__ import __version__
from .config import build_config, sanitize
from .diagnose import run_diagnostics
from .util import (
    ANALYZE_PROGRESS_METRICS,
    AWS_RDS_HOSTNAME_SUFFIX,
    AZURE_DEPLOYMENT_TYPE_TO_RESOURCE_TYPE,
    BUFFERCACHE_METRICS,
    CLUSTER_VACUUM_PROGRESS_METRICS,
    CONNECTION_METRICS,
    CONNECTION_METRICS_BY_DB,
    COUNT_METRICS,
    FUNCTION_METRICS,
    IDLE_TX_LOCK_AGE_METRICS,
    INDEX_PROGRESS_METRICS,
    QUERY_PG_CONTROL_CHECKPOINT,
    QUERY_PG_CONTROL_CHECKPOINT_LT_10,
    QUERY_PG_REPLICATION_SLOTS,
    QUERY_PG_REPLICATION_SLOTS_STATS,
    QUERY_PG_REPLICATION_STATS_METRICS,
    QUERY_PG_STAT_DATABASE,
    QUERY_PG_STAT_DATABASE_CONFLICTS,
    QUERY_PG_STAT_RECOVERY_PREFETCH,
    QUERY_PG_STAT_WAL_RECEIVER,
    QUERY_PG_UPTIME,
    QUERY_PG_WAIT_EVENT_METRICS,
    REPLICATION_METRICS,
    SLRU_METRICS,
    SNAPSHOT_TXID_METRICS,
    SNAPSHOT_TXID_METRICS_LT_13,
    STAT_IO_METRICS,
    STAT_SUBSCRIPTION_METRICS,
    STAT_SUBSCRIPTION_STATS_METRICS,
    STAT_SUBSCRIPTION_STATS_METRICS_LT_19,
    STAT_WAL_METRICS,
    STAT_WAL_METRICS_LT_18,
    SUBSCRIPTION_STATE_METRICS,
    VACUUM_PROGRESS_METRICS,
    VACUUM_PROGRESS_METRICS_LT_17,
    WAL_FILE_METRICS,
    DatabaseConfigurationError,
    DatabaseHealthCheckError,  # noqa: F401
    fmt,
    get_schema_field,
    payload_pg_version,
    warning_with_tags,
)
from .version_utils import V9, V9_2, V10, V12, V13, V14, V15, V16, V17, V18, V19, PostgresVersion, VersionUtils

try:
    import datadog_agent
except ImportError:
    from datadog_checks.base.stubs import datadog_agent

if TYPE_CHECKING:
    from .remote_query import PostgresRemoteQueryHandler

MAX_CUSTOM_RESULTS = 100

# Bound on one server-side interrupt of a live remote-query statement, sent from the
# cancellation thread when the check is unscheduled. A cancel request is a single
# protocol round trip, so this only guards against an unreachable server stalling the
# unschedule path; a failed interrupt leaves the cooperative run guard as the bound.
REMOTE_QUERY_CANCEL_REQUEST_TIMEOUT_S = 5.0

PG_SETTINGS_QUERY = "SELECT name, setting FROM pg_settings WHERE name IN (%s, %s, %s, %s)"


class PostgreSql(DatabaseCheck):
    """Collects per-database, and optionally per-relation metrics, custom metrics"""

    DBMS = 'postgres'

    __NAMESPACE__ = 'postgresql'

    SOURCE_TYPE_NAME = 'postgresql'
    SERVICE_CHECK_NAME = 'postgres.can_connect'

    HA_SUPPORTED = True

    def get_remote_query_handler(self) -> 'PostgresRemoteQueryHandler':
        """One remote-query capability handler composed with this check, created per bridge call.

        The function-local import keeps the optional remote-query runtime out of ordinary
        monitoring startup; the handler itself is cheap to construct and holds only this
        check, never request state.
        """
        from .remote_query import PostgresRemoteQueryHandler

        return PostgresRemoteQueryHandler(self)

    @contextlib.contextmanager
    def remote_query_connection(self, dbname: str):
        """One pool connection for a remote query, server-side interruptible while in use.

        The connection is registered for exactly the window the remote query holds it, so
        `_on_cancel` can send a protocol-level cancel request to a statement that is
        blocked before its first result row — the cooperative run guard only runs between
        reads — instead of letting it run to its deadline on a check being unscheduled.
        Registration ends before the connection returns to the pool. Scheduled monitoring
        queries never enter this registry, so an unschedule never interrupts them.
        """
        with self.db_pool.get_connection(dbname) as conn:
            with self._remote_query_connections_lock:
                self._remote_query_connections.add(conn)
            try:
                yield conn
            finally:
                with self._remote_query_connections_lock:
                    self._remote_query_connections.discard(conn)

    def __init__(self, name, init_config, instances):
        super(PostgreSql, self).__init__(name, init_config, instances)
        # Live remote-query connections, registered for the whole window a remote query
        # uses them so the cancellation thread can interrupt the in-flight statement
        # server-side. Initialized before anything that can raise so the cancel path
        # always finds usable state.
        self._remote_query_connections: set[psycopg.Connection] = set()
        self._remote_query_connections_lock = threading.Lock()
        self.health = PostgresHealth(self)
        self._resolved_hostname = None
        self._database_hostname = None
        self._db = None
        self._cloud_metadata: dict[str, dict] = None
        self.version = None
        self.raw_version = None
        self.system_identifier = None
        self.cluster_name = None
        self.is_aurora = None
        self.wal_level = None
        self._version_utils = VersionUtils()
        self._last_automatic_diagnostics_run = 0

        config, validation_result = build_config(self)
        self._config = config
        self._validation_result = validation_result
        # Log validation errors and warnings
        for error in validation_result.errors:
            self.log.error(error)
        for warning in validation_result.warnings:
            self.log.warning(warning)

        self.tag_manager.set_tags_from_list(self._config.tags, replace=True)
        self.add_core_tags()

        # Submit the initialization health event in case the `check` method is never called
        self._submit_initialization_health_event()

        # Abort initializing the check if the config is invalid
        if validation_result.valid is False:
            self.log.error("Configuration validation failed: %s", validation_result.errors)
            raise validation_result.errors[0]

        self.set_resource_tags()
        self.pg_settings = {}
        self._warnings_by_code = {}
        self.db_pool = LRUConnectionPoolManager(
            max_db=self._config.max_connections,
            base_conn_args=self.build_connection_args(),
            statement_timeout=self._config.query_timeout,
            sqlascii_encodings=self._config.query_encodings,
            token_provider=self.build_token_provider(),
        )
        self.metrics_cache = PostgresMetricsCache(self._config)
        # Only tests read these; the registry owns the jobs. Remove them once DatabaseCheck
        # exposes a public job accessor. Jobs the configuration does not enable stay None.
        self.statement_metrics = None
        self.statement_samples = None
        self.metadata_samples = None
        self.data_observability = None
        self._register_async_jobs()
        self._relations_manager = RelationsManager(self._config.relations, self._config.max_relations)
        self._clean_state()
        self._query_manager = QueryManager(self, lambda _: None, queries=[])  # query executor is set later
        self.check_initializations.append(
            lambda: RelationsManager.validate_relations_config(list(self._config.relations))
        )
        self.check_initializations.append(self.set_resolved_hostname_metadata)
        self.check_initializations.append(self._run_automatic_diagnostics)
        self.check_initializations.append(self._connect)
        self.check_initializations.append(self.load_cluster_name)
        self.check_initializations.append(self.load_version)
        self.check_initializations.append(self._initialize_statement_metrics)
        self.check_initializations.append(self.load_system_identifier)
        self.check_initializations.append(self.initialize_is_aurora)
        self.check_initializations.append(self._query_manager.compile_queries)
        self.autodiscovery = self._build_autodiscovery()
        self._dynamic_queries = []
        # _database_instance_emitted: limit the collection and transmission of the database instance metadata
        self._database_instance_emitted = TTLCache(
            maxsize=1,
            ttl=self._config.database_instance_collection_interval,
        )  # type: TTLCache

        self.diagnosis.register(functools.partial(run_diagnostics, self))

    def database_monitoring_column_statistics(self, raw_event: str):
        self.event_platform_event(raw_event, "dbm-column-statistics")

    def _submit_initialization_health_event(self):
        try:
            # Handle the config validation result after we've set tags so those tags are included in the health event
            # TODO: Use the submission debouncer to only send this every 6 hours
            self.health.submit_health_event(
                name=HealthEvent.INITIALIZATION,
                status=HealthStatus.ERROR
                if not self._validation_result.valid
                else HealthStatus.WARNING
                if self._validation_result.warnings
                else HealthStatus.OK,
                cooldown_time=60 * 60 * 6,  # 6 hours
                data={
                    "errors": [str(error) for error in self._validation_result.errors],
                    "warnings": self._validation_result.warnings,
                    "initialized_at": self._validation_result.created_at,
                    "config": sanitize(self._config),
                    "instance": sanitize(self.instance),
                    "features": self._validation_result.features,
                },
            )
        except Exception as e:
            self.log.error("Error submitting health event for initialization: %s", e)

    def _build_autodiscovery(self):
        if not self._config.database_autodiscovery.enabled:
            return None

        if not self._config.relations:
            self.log.warning(
                "Database autodiscovery is enabled, but relation-level metrics are not being collected."
                "All metrics will be gathered from global view."
            )

        discovery = PostgresAutodiscovery(
            self,
            self._config.database_autodiscovery.global_view_db,
            self._config.database_autodiscovery,
            self._config.idle_connection_timeout,
        )
        return discovery

    @property
    def tags_without_db(self):
        return self.tag_manager.get_tags(include_db=False)

    def add_core_tags(self):
        """
        Add tags that should be attached to every metric/event but which require check calculations outside the config.
        """
        self.tag_manager.set_tag("database_hostname", self.database_hostname, replace=True)
        self.tag_manager.set_tag("database_instance", self.database_identifier, replace=True)

    def set_resource_tags(self):
        if self._config.gcp.project_id and self._config.gcp.instance_id:
            self.tag_manager.set_tag(
                "dd.internal.resource",
                "gcp_sql_database_instance:{}:{}".format(self._config.gcp.project_id, self._config.gcp.instance_id),
            )
        if self._config.aws.instance_endpoint:
            self.tag_manager.set_tag(
                "dd.internal.resource",
                "aws_rds_instance:{}".format(self._config.aws.instance_endpoint),
            )
        elif AWS_RDS_HOSTNAME_SUFFIX in self.resolved_hostname:
            # allow for detecting if the host is an RDS host, and emit
            # the resource properly even if the `aws` config is unset
            self.tag_manager.set_tag(
                "dd.internal.resource",
                "aws_rds_instance:{}".format(self.resolved_hostname),
            )
        if self._config.azure.deployment_type and self._config.azure.fully_qualified_domain_name:
            deployment_type = self._config.azure.deployment_type
            # some `deployment_type`s map to multiple `resource_type`s
            resource_type = AZURE_DEPLOYMENT_TYPE_TO_RESOURCE_TYPE.get(deployment_type)
            if resource_type:
                self.tag_manager.set_tag(
                    "dd.internal.resource",
                    "{}:{}".format(resource_type, self._config.azure.fully_qualified_domain_name),
                )
        # finally, tag the `database_instance` resource for this instance
        # metrics intake will use this tag to add all the tags for the instance
        self.tag_manager.set_tag(
            "dd.internal.resource",
            "database_instance:{}".format(self.database_identifier),
        )

    def _new_query_executor(self, queries, db):
        return QueryExecutor(
            functools.partial(self.execute_query_raw, db=db),
            self,
            queries=queries,
            tags=self.tags_without_db,
            hostname=self.reported_hostname,
            track_operation_time=True,
        )

    def execute_query_raw(self, query, db):
        with db() as conn:
            with conn.cursor() as cursor:
                cursor.execute(query)
                rows = cursor.fetchall()
                return rows

    def _close_db(self):
        if self._db:
            try:
                self._db.close()
            except Exception:
                pass
            finally:
                self._db = None

    @contextlib.contextmanager
    def db(self):
        """
        db context manager that yields a healthy connection to the main database
        """
        if self._db and not self._db.closed:
            transaction_status = self._db.info.transaction_status
            if transaction_status == psycopg.pq.TransactionStatus.ACTIVE:
                # A previous command was interrupted without its result being consumed (for example, a socket
                # error raised by psycopg while waiting on the server). libpq still considers it in flight and
                # rejects every new command with "another command is already in progress", so the connection
                # can't be reused.
                self.log.warning(
                    "Connection to the database %s was left with a command in progress, reconnecting",
                    self._config.dbname,
                )
                self._close_db()
            elif transaction_status in (psycopg.pq.TransactionStatus.INTRANS, psycopg.pq.TransactionStatus.INERROR):
                self._db.rollback()
        if not self._db or self._db.closed:
            # if the connection is closed, we need to reinitialize the connection
            self._db = self._new_connection(self._config.dbname)
            # once the connection is reinitialized, we need to reload the pg_settings
            self._load_pg_settings(self._db)
        try:
            yield self._db
        except (psycopg.InterfaceError, InterruptedError):
            # if we get an interface error or an interrupted error,
            # we gracefully close the connection
            self.log.warning(
                "Connection to the database %s has been interrupted, closing connection", self._config.dbname
            )
            self._close_db()
            raise
        except Exception:
            self.log.exception("Unhandled exception while using database connection %s", self._config.dbname)
            raise

    def _connection_health_check(self, conn):
        try:
            # run a simple query to check if the connection is healthy
            # health check should run after a connection is established
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchall()
                self.log.debug("Connection health check passed for database %s", conn.info.dbname)
        except psycopg.Error as e:
            err_msg = f"Database {self._config.dbname} connection health check failed: {str(e)}"
            self.log.error(err_msg)
            raise DatabaseHealthCheckError(err_msg)

    @property
    def dynamic_queries(self):
        if self._dynamic_queries:
            return self._dynamic_queries

        if self.version is None:
            self.log.debug("Version set to None due to incorrect identified version, aborting dynamic queries")
            return None

        self.log.debug("Generating dynamic queries")
        queries = []
        per_database_queries = []  # queries that need to be run per database, used for autodiscovery
        if self.version >= V9_2:
            q_pg_stat_database = copy.deepcopy(QUERY_PG_STAT_DATABASE)
            q_pg_stat_database_conflicts = copy.deepcopy(QUERY_PG_STAT_DATABASE_CONFLICTS)
            conditions = []
            if not self._config.dbstrict:
                conditions.append("NOT datistemplate")
            if len(self._config.ignore_databases) > 0:
                conditions.extend("datname not ilike '{}'".format(db) for db in self._config.ignore_databases)
            if self._config.dbstrict:
                conditions.append("datname in('{}')".format(self._config.dbname))
            where_clause = " WHERE " + " AND ".join(conditions)
            q_pg_stat_database["query"] += where_clause
            q_pg_stat_database_conflicts["query"] += where_clause

            queries.extend(
                [
                    q_pg_stat_database,
                    q_pg_stat_database_conflicts,
                    QUERY_PG_UPTIME,
                ]
            )

        if self.is_aurora and self.wal_level != 'logical':
            self.log.debug("logical wal_level is required to use pg_current_wal_lsn() on Aurora")

        else:
            self.log.debug("Adding control checkpoint metrics")

            if self.version >= V10:
                queries.append(QUERY_PG_CONTROL_CHECKPOINT)

            else:
                queries.append(QUERY_PG_CONTROL_CHECKPOINT_LT_10)

        if self.version >= V10:
            # Wal receiver is not supported on aurora
            # select * from pg_stat_wal_receiver;
            # ERROR:  Function pg_stat_get_wal_receiver() is currently not supported in Aurora
            if self.is_aurora is False:
                queries.append(QUERY_PG_STAT_WAL_RECEIVER)
                if self._config.collect_wal_metrics is not False:
                    # collect wal metrics for pg >= 10 by default (uses pg_ls_waldir via SQL)
                    # unless the user has explicitly disabled it
                    queries.append(WAL_FILE_METRICS)
            if self._config.collect_buffercache_metrics:
                queries.append(BUFFERCACHE_METRICS)
            queries.append(QUERY_PG_REPLICATION_SLOTS)
            queries.append(QUERY_PG_REPLICATION_STATS_METRICS)
            queries.append(VACUUM_PROGRESS_METRICS if self.version >= V17 else VACUUM_PROGRESS_METRICS_LT_17)
            queries.append(STAT_SUBSCRIPTION_METRICS)
            queries.append(QUERY_PG_WAIT_EVENT_METRICS)

        if self.version >= V12:
            queries.append(CLUSTER_VACUUM_PROGRESS_METRICS)
            queries.append(INDEX_PROGRESS_METRICS)

        if self.version >= V13:
            queries.append(ANALYZE_PROGRESS_METRICS)
            queries.append(SNAPSHOT_TXID_METRICS)
        if self.version < V13:
            queries.append(SNAPSHOT_TXID_METRICS_LT_13)
        if self.version >= V14:
            if self.is_aurora is False:
                if self.version >= V18:
                    queries.append(STAT_WAL_METRICS)
                else:
                    queries.append(STAT_WAL_METRICS_LT_18)
            queries.append(QUERY_PG_REPLICATION_SLOTS_STATS)
            queries.append(SUBSCRIPTION_STATE_METRICS)
        if self.version >= V15:
            queries.append(
                STAT_SUBSCRIPTION_STATS_METRICS if self.version >= V19 else STAT_SUBSCRIPTION_STATS_METRICS_LT_19
            )
            queries.append(QUERY_PG_STAT_RECOVERY_PREFETCH)
        if self.version >= V16:
            if self._config.dbm:
                queries.append(STAT_IO_METRICS)

        if self._config.dbm and self._config.locks_idle_in_transaction.enabled:
            query_def = copy.deepcopy(IDLE_TX_LOCK_AGE_METRICS)
            query_def['collection_interval'] = self._config.locks_idle_in_transaction.collection_interval
            max_rows = self._config.locks_idle_in_transaction.max_rows
            query_def['query'] = query_def['query'].format(max_rows=max_rows)
            per_database_queries.append(query_def)

        if not queries:
            self.log.debug("no dynamic queries defined")
            return None

        # Dynamic queries for relationsmanager
        if self._config.relations:
            for query in DYNAMIC_RELATION_QUERIES:
                query = copy.copy(query)
                formatted_query = self._relations_manager.filter_relation_query(query['query'], 'nspname')
                query['query'] = formatted_query
                per_database_queries.append(query)

        if self.autodiscovery:
            # Executors compiled from previous definitions must not be reused.
            self._per_database_query_defs = per_database_queries
            self._per_database_executors = {}
        else:
            queries.extend(per_database_queries)
        self._dynamic_queries.append(self._new_query_executor(queries, db=self.db))
        for dynamic_query in self._dynamic_queries:
            dynamic_query.compile_queries()
        self.log.debug("initialized %s dynamic querie(s)", len(queries))

        return self._dynamic_queries

    def _register_async_jobs(self):
        """Build and register the async jobs enabled by this check's configuration."""
        if self._config.dbm:
            # Built before the server version is known; _initialize_statement_metrics replaces it
            # with the collector that suits the version.
            self.statement_metrics = self.register_async_job(PostgresStatementMetrics(self, self._config))
            self.statement_samples = self.register_async_job(PostgresStatementSamples(self, self._config))
        if self._config.dbm or self._config.data_observability.enabled:
            self.metadata_samples = self.register_async_job(PostgresMetadata(self, self._config))
        if self._config.data_observability.enabled:
            self.data_observability = self.register_async_job(PostgresDataObservability(self, self._config))

    def _on_cancel(self) -> None:
        """Stop the async jobs, then interrupt live remote-query statements server-side.

        A protocol-level cancel request on each registered connection's own cancel key: it
        needs no privilege beyond the connection itself and never touches the scheduled
        monitoring queries. This is the only lever that reaches a statement blocked before
        its first result row, where the cooperative guard has not run yet. Runs on the
        cancellation thread, outside the lifecycle lock; finalization still waits for the
        query to unwind.
        """
        super()._on_cancel()
        with self._remote_query_connections_lock:
            connections = list(self._remote_query_connections)
        for conn in connections:
            try:
                conn.cancel_safe(timeout=REMOTE_QUERY_CANCEL_REQUEST_TIMEOUT_S)
            except Exception:
                # Fixed text only: the driver's exception can quote connection strings or
                # identifiers. A failed interrupt leaves the cooperative run guard as the bound.
                self.log.debug("Unable to interrupt a remote query statement during cancellation")

    def shutdown(self) -> None:
        """Release the resources this check holds for its whole lifetime."""
        self._clean_state()
        self._query_manager = None
        self.health = None
        self._close_db()
        self._close_db_pool()

    def _clean_state(self):
        self.log.debug("Cleaning state")
        self.metrics_cache.clean_state()
        self._dynamic_queries = []
        self._per_database_query_defs: list[dict] = []
        self._per_database_executors: dict[str, QueryExecutor] = {}

    def _get_debug_tags(self):
        return ['agent_hostname:{}'.format(self.agent_hostname)]

    def _get_replication_role(self):
        with self.db() as conn:
            with conn.cursor() as cursor:
                cursor.execute('SELECT pg_is_in_recovery();')
                role = cursor.fetchone()[0]
                # value fetched for role is of <type 'bool'>
                return "standby" if role else "master"

    def _update_replication_role_tags(self, replication_role: str) -> None:
        self.tag_manager.set_tag('replication_role', replication_role, replace=True)
        if self.is_aurora:
            aurora_role = 'reader' if replication_role == 'standby' else 'writer'
            self.tag_manager.set_tag('aurora_role', aurora_role, replace=True)

    def _collect_wal_metrics(self):
        if self.version >= V10:
            # _collect_stats will gather wal file metrics
            # for PG >= V10
            return
        wal_file_age = self._get_local_wal_file_age()
        if wal_file_age is not None:
            self.gauge(
                "wal_age",
                wal_file_age,
                tags=self.tags_without_db,
                hostname=self.reported_hostname,
            )

    def _get_local_wal_file_age(self):
        wal_log_dir = os.path.join(self._config.data_directory, "pg_xlog")
        if not os.path.isdir(wal_log_dir):
            self.log.warning(
                "Cannot access WAL log directory: %s. Ensure that you are "
                "running the agent on your local postgres database.",
                wal_log_dir,
            )
            return None

        all_dir_contents = os.listdir(wal_log_dir)
        all_files = [f for f in all_dir_contents if os.path.isfile(os.path.join(wal_log_dir, f))]

        # files extensions that are not valid WAL files
        exluded_file_exts = [".backup", ".history"]
        all_wal_files = [
            os.path.join(wal_log_dir, file_name)
            for file_name in all_files
            if not any(ext for ext in exluded_file_exts if file_name.endswith(ext))
        ]
        if len(all_wal_files) < 1:
            self.log.warning("No WAL files found in directory: %s.", wal_log_dir)
            return None

        oldest_file = min(all_wal_files, key=os.path.getctime)
        now = time()
        oldest_file_age = now - os.path.getctime(oldest_file)
        return oldest_file_age

    def load_system_identifier(self):
        with self.db() as conn:
            with conn.cursor() as cursor:
                cursor.execute('SELECT system_identifier FROM pg_control_system();')
                self.system_identifier = cursor.fetchone()[0]

    def load_cluster_name(self):
        with self.db() as conn:
            with conn.cursor() as cursor:
                cursor.execute('SHOW cluster_name;')
                self.cluster_name = cursor.fetchone()[0]

    def load_version(self):
        version_num, raw_version = self._version_utils.get_version_info(self.db())
        version = PostgresVersion.from_version_num(version_num)
        self.version = version
        self.raw_version = raw_version
        self.set_metadata(
            'version',
            self.raw_version,
            scheme='parts',
            final_scheme='semver',
            part_map={
                'major': str(self.version.major),
                'minor': str(self.version.minor),
                'patch': str(self.version.patch),
            },
        )

    def _initialize_statement_metrics(self):
        if not self._config.dbm:
            return
        custom_pgss_view = self._config.pg_stat_statements_view != 'pg_stat_statements'
        if self._config.query_metrics.incremental_query_metrics and self.version < V10:
            self.log.warning(
                "incremental_query_metrics requires PostgreSQL 10 or later (detected version: %s). "
                "Falling back to the legacy query metrics collector.",
                self.version,
            )
        elif self._config.query_metrics.incremental_query_metrics and custom_pgss_view:
            self.log.warning(
                "incremental_query_metrics requires calling the pg_stat_statements extension function directly "
                "and cannot be used with a custom configured pg_stat_statements_view (%s). "
                "Falling back to the legacy query metrics collector.",
                self._config.pg_stat_statements_view,
            )

        if self._config.query_metrics.incremental_query_metrics and self.version >= V10 and not custom_pgss_view:
            self.log.info("Using incremental query metrics collector")
            collector = PostgresStatementMetricsV2(self, self._config)
        else:
            if not self._config.query_metrics.incremental_query_metrics:
                self.log.info("Using legacy query metrics collector (full pg_stat_statements load)")
            collector = PostgresStatementMetrics(self, self._config)
        # Both collectors use the same job name, so registering replaces the instance built in
        # _register_async_jobs.
        self.statement_metrics = self.register_async_job(collector)

    def initialize_is_aurora(self):
        if self.is_aurora is None:
            self.is_aurora = self._version_utils.is_aurora(self.db())
        return self.is_aurora

    def _get_wal_level(self):
        with self.db() as conn:
            with conn.cursor() as cursor:
                cursor.execute('SHOW wal_level;')
                wal_level = cursor.fetchone()[0]
                return wal_level

    @property
    def reported_hostname(self):
        # type: () -> str
        if self._config.exclude_hostname:
            return None
        return self.resolved_hostname

    @property
    def resolved_hostname(self):
        # type: () -> str
        if self._resolved_hostname is None:
            if self._config.reported_hostname:
                self._resolved_hostname = self._config.reported_hostname
            else:
                self._resolved_hostname = self.resolve_db_host()
        return self._resolved_hostname

    @property
    def database_identifier_template(self) -> str:
        return self._config.database_identifier.template

    @property
    def database_identifier_params(self) -> dict:
        return {
            'resolved_hostname': self.resolved_hostname,
            'host': str(self._config.host),
            'port': str(self._config.port),
        }

    @property
    def cloud_metadata(self):
        if self._cloud_metadata is None:
            self._cloud_metadata = {
                "aws": self._config.aws.model_dump(),
                "azure": self._config.azure.model_dump(),
                "gcp": self._config.gcp.model_dump(),
            }
        return self._cloud_metadata

    def set_resolved_hostname_metadata(self):
        """
        set_resolved_hostname_metadata cannot be invoked in the __init__ method because it calls self.set_metadata.
        self.set_metadata can only be called successfully after the __init__ method has completed because
        it relies on the metadata manager, which in turn relies on having a check_id set. The Agent only
        sets the check_id after initialization has completed.
        """
        self.set_metadata('resolved_hostname', self._resolved_hostname)

    @property
    def database_hostname(self):
        # type: () -> str
        if self._database_hostname is None:
            self._database_hostname = self.resolve_db_host()
        return self._database_hostname

    def resolve_db_host(self):
        return agent_host_resolver(self._config.host)

    def _run_query_scope(self, scope, is_custom_metrics, cols, descriptors, dbname=None):
        if scope is None:
            return None
        if scope == REPLICATION_METRICS or not self.version >= V9:
            log_func = self.log.debug
        else:
            log_func = self.log.warning

        results = None
        is_relations = scope.get('relation') and self._relations_manager.has_relations
        try:
            with self.db() if dbname is None else self.db_pool.get_connection(dbname) as conn:
                with conn.cursor() as cursor:
                    query = fmt.format(scope['query'], metrics_columns=", ".join(cols))
                    with tracked_query(check=self, operation='custom_metrics' if is_custom_metrics else scope['name']):
                        # if this is a relation-specific query, we need to list all relations last
                        if is_relations:
                            schema_field = get_schema_field(descriptors)
                            query = self._relations_manager.filter_relation_query(query, schema_field)
                        else:
                            query = query.replace(r'%', r'%%')
                        self.log.debug("Running query: %s", query)
                        cursor.execute(query)

                        results = cursor.fetchall()
                        if not results:
                            return None

                        if is_custom_metrics and len(results) > MAX_CUSTOM_RESULTS:
                            self.log.debug(
                                "Query: %s returned more than %s results (%s). Truncating",
                                query,
                                MAX_CUSTOM_RESULTS,
                                len(results),
                            )
                            results = results[:MAX_CUSTOM_RESULTS]

                        if is_relations and len(results) > self._config.max_relations:
                            self.log.debug(
                                "Query: %s returned more than %s results (%s). "
                                "Truncating. You can edit this limit by setting the `max_relations` config option",
                                query,
                                self._config.max_relations,
                                len(results),
                            )
                            results = results[: self._config.max_relations]

                        return results

        except psycopg.errors.FeatureNotSupported as e:
            # This happens for example when trying to get replication metrics from readers in Aurora. Let's ignore it.
            log_func(e)
            self.log.debug("Disabling replication metrics")
            self.metrics_cache.replication_metrics = {}
        except psycopg.errors.UndefinedFunction as e:
            log_func(e)
            log_func(
                "It seems the PG version has been incorrectly identified as %s. "
                "A reattempt to identify the right version will happen on next agent run." % self.version
            )
            self._clean_state()
        except (psycopg.ProgrammingError, psycopg.errors.QueryCanceled) as e:
            log_func("Not all metrics may be available: %s" % str(e))
        except psycopg.Error as e:
            log_func(
                "Error while executing query: %s. ",
                e,
            )

            return None

    def _query_scope(self, scope, instance_tags, is_custom_metrics, dbname=None):
        if scope is None:
            return None
        # build query
        cols = list(scope['metrics'])  # list of metrics to query, in some order
        # we must remember that order to parse results

        # A descriptor is the association of a Postgres column name (e.g. 'schemaname')
        # to a tag name (e.g. 'schema').
        descriptors = scope['descriptors']
        results = self._run_query_scope(scope, is_custom_metrics, cols, descriptors, dbname=dbname)
        if not results:
            return None

        # Parse and submit results.

        num_results = 0

        for row in results:
            # A row contains descriptor values on the left (used for tagging), and
            # metric values on the right (used as values for metrics).
            # E.g.: (descriptor, descriptor, ..., value, value, value, value, ...)

            expected_number_of_columns = len(descriptors) + len(cols)
            if len(row) != expected_number_of_columns:
                raise RuntimeError(
                    'Row does not contain enough values: expected {} ({} descriptors + {} columns), got {}'.format(
                        expected_number_of_columns, len(descriptors), len(cols), len(row)
                    )
                )

            descriptor_values = row[: len(descriptors)]
            column_values = row[len(descriptors) :]

            # build a map of descriptors and their values
            desc_map = {name: value for (_, name), value in zip(descriptors, descriptor_values)}

            # Build tags.

            # Add tags from the instance.
            # Special-case the "db" tag, which overrides the one that is passed as instance_tag
            # The reason is that pg_stat_database returns all databases regardless of the
            # connection.
            if not scope['relation'] and not scope.get('use_global_db_tag', False):
                tags = copy.copy(self.tags_without_db)
            elif dbname is not None:
                # if dbname is specified in this function, we are querying an autodiscovered database
                # and we need to tag it
                tags = copy.copy(self.tags_without_db)
                tags.append("db:{}".format(dbname))
            else:
                tags = copy.copy(instance_tags)

            # Add tags from descriptors.
            tags += [("%s:%s" % (k, v)) for (k, v) in desc_map.items()]

            # Submit metrics to the Agent.
            for column, value in zip(cols, column_values):
                name, submit_metric = scope['metrics'][column]
                submit_metric(self, name, value, tags=set(tags), hostname=self.reported_hostname)

                # if relation-level metrics idx_scan or seq_scan, cache it
                if name in ('index_scans', 'seq_scans'):
                    self._cache_table_activity(dbname, desc_map['table'], name, value)

            num_results += 1

        return num_results

    def _cache_table_activity(
        self,
        dbname: str,
        tablename: str,
        metric_name: str,
        value: int,
    ):
        db = dbname if self.autodiscovery else self._config.dbname
        if db not in self.metrics_cache.table_activity_metrics.keys():
            self.metrics_cache.table_activity_metrics[db] = {}
        if tablename not in self.metrics_cache.table_activity_metrics[db].keys():
            self.metrics_cache.table_activity_metrics[db][tablename] = {
                'index_scans': 0,
                'seq_scans': 0,
            }

        self.metrics_cache.table_activity_metrics[db][tablename][metric_name] = value

    def _collect_metric_autodiscovery(self, collectors: list[tuple[str, Callable[[str], None]]]):
        """
        Collect metrics for every autodiscovered database, visiting each database once so its
        connection pool stays warm across all of its queries.

        Each `collectors` entry pairs a telemetry scope type with a function that collects that group
        for one database; time is reported per group. A group that raises for one database does not
        skip that database's remaining groups.
        """
        if not self.autodiscovery or not collectors:
            return

        elapsed_ms_by_scope_type = defaultdict(float)
        databases = self.autodiscovery.get_items()
        self._prune_per_database_executors(databases)
        for db in databases:
            for scope_type, collect in collectors:
                start_time = time()
                try:
                    collect(db)
                except Exception as e:
                    self.log.error("Error collecting metrics for database %s %s", db, str(e))
                finally:
                    elapsed_ms_by_scope_type[scope_type] += (time() - start_time) * 1000

        for scope_type, _ in collectors:
            self._report_autodiscovery_timing(scope_type, elapsed_ms_by_scope_type[scope_type])

    def _collect_scopes(self, scopes: list[dict], instance_tags: list[str], dbname: str) -> None:
        for scope in scopes:
            self._query_scope(scope, instance_tags, False, dbname=dbname)

    def _execute_per_database_queries(self, dbname: str) -> None:
        self._per_database_executor(dbname).execute()

    def _per_database_executor(self, dbname: str) -> QueryExecutor:
        """
        Executors are kept per database because each `Query` tracks its own last execution time;
        a shared executor would run `collection_interval` queries for only the first database.
        """
        executor = self._per_database_executors.get(dbname)
        if executor is None:
            executor = self._new_query_executor(
                self._per_database_query_defs, db=functools.partial(self.db_pool.get_connection, dbname)
            )
            executor.compile_queries()
            self._per_database_executors[dbname] = executor
        return executor

    def _prune_per_database_executors(self, databases: list[str]) -> None:
        for dbname in self._per_database_executors.keys() - set(databases):
            del self._per_database_executors[dbname]

    def _report_autodiscovery_timing(self, scope_type: str, elapsed_ms: float) -> None:
        self.histogram(
            f"dd.postgres.{scope_type}.time",
            elapsed_ms,
            tags=self.tags + self._get_debug_tags(),
            hostname=self.reported_hostname,
            raw=True,
        )
        telemetry_metric = scope_type.replace("_", "", 1)  # remove the first underscore to match telemetry convention
        datadog_agent.emit_agent_telemetry("postgres", f"{telemetry_metric}_ms", elapsed_ms, "histogram")
        if elapsed_ms > self._config.min_collection_interval * 1000:
            self.record_warning(
                DatabaseConfigurationError.autodiscovered_metrics_exceeds_collection_interval,
                warning_with_tags(
                    "Collecting metrics on autodiscovery metrics took %d ms, which is longer than "
                    "the minimum collection interval. Consider increasing the min_collection_interval parameter "
                    "in the postgres yaml configuration.",
                    int(elapsed_ms),
                    code=DatabaseConfigurationError.autodiscovered_metrics_exceeds_collection_interval.value,
                    min_collection_interval=self._config.min_collection_interval,
                ),
            )

    def _emit_running_metric(self):
        self.gauge("running", 1, tags=self.tags_without_db, hostname=self.reported_hostname)

    def _get_connection_metrics_by_db(self):
        connection_metrics_by_db = copy.deepcopy(CONNECTION_METRICS_BY_DB)
        if self._config.dbstrict:
            escaped_dbname = self._config.dbname.replace("'", "''")
            conditions = [f"(NOT datistemplate OR datname = '{escaped_dbname}')"]
        else:
            conditions = ["NOT datistemplate"]
        if len(self._config.ignore_databases) > 0:
            escaped_databases = ["'{}'".format(db.replace("'", "''")) for db in self._config.ignore_databases]
            conditions.append("datname NOT IN ({})".format(", ".join(escaped_databases)))
        where_clause = f"WHERE {' AND '.join(conditions)}"
        # Preserve literal braces through the metric query formatter.
        where_clause = where_clause.replace("{", "{{").replace("}", "}}")
        connection_metrics_by_db["query"] = connection_metrics_by_db["query"].format(where_clause=where_clause)
        return connection_metrics_by_db

    def _collect_stats(self, instance_tags):
        """Query pg_stat_* for various metrics
        If relations is not an empty list, gather per-relation metrics
        on top of that.
        If custom_metrics is not an empty list, gather custom metrics defined in postgres.yaml
        """
        db_instance_metrics = self.metrics_cache.get_instance_metrics(self.version)
        bgw_instance_metrics = self.metrics_cache.get_bgw_metrics(self.version)
        archiver_instance_metrics = self.metrics_cache.get_archiver_metrics(self.version)

        metric_scope = [CONNECTION_METRICS]

        connection_metrics_by_db = self._get_connection_metrics_by_db()
        metric_scope.append(connection_metrics_by_db)
        self.log.debug("Connection Metrics by DB query [%s]", connection_metrics_by_db["query"])

        per_database_metric_scope = []

        if self._config.collect_function_metrics:
            # Function metrics are collected from all databases discovered
            per_database_metric_scope.append(FUNCTION_METRICS)
        if self._config.collect_count_metrics:
            # Count metrics are collected from all databases discovered
            per_database_metric_scope.append(COUNT_METRICS)
        if self.version >= V13:
            metric_scope.append(SLRU_METRICS)

        # Do we need relation-specific metrics?
        relations_scopes = []
        if self._config.relations:
            relations_scopes = list(RELATION_METRICS)

            if self._config.collect_bloat_metrics:
                relations_scopes.extend([INDEX_BLOAT, TABLE_BLOAT])

            # If autodiscovery is enabled, relation metrics are collected from all databases found
            # in the single autodiscovery pass below. Otherwise, continue just with dbname.
            if not self.autodiscovery:
                metric_scope.extend(relations_scopes)
                relations_scopes = []

        replication_metrics = self.metrics_cache.get_replication_metrics(self.version, self.is_aurora)
        if replication_metrics:
            replication_metrics_query = copy.deepcopy(REPLICATION_METRICS)
            replication_metrics_query['metrics'] = replication_metrics
            metric_scope.append(replication_metrics_query)

        results_len = self._query_scope(db_instance_metrics, instance_tags, False)
        if results_len is not None:
            self.gauge(
                "db.count",
                results_len,
                tags=self.tags_without_db,
                hostname=self.reported_hostname,
            )

        self._query_scope(bgw_instance_metrics, instance_tags, False)
        self._query_scope(archiver_instance_metrics, instance_tags, False)

        if self._config.collect_checksum_metrics and self.version >= V12:
            # SHOW queries need manual cursor execution so can't be bundled with the metrics
            with self.db() as conn:
                with conn.cursor() as cursor:
                    cursor.execute("SHOW data_checksums;")
                    enabled = cursor.fetchone()[0]
                    self.count(
                        "checksums.enabled",
                        1,
                        tags=self.tags_without_db + ["enabled:" + "true" if enabled == "on" else "false"],
                        hostname=self.reported_hostname,
                    )
        if self._config.collect_activity_metrics:
            activity_metrics = self.metrics_cache.get_activity_metrics(self.version)
            self._query_scope(activity_metrics, instance_tags, False)

        # Must be built before the autodiscovery pass, which uses the per-database query definitions.
        dynamic_queries = self.dynamic_queries

        # With autodiscovery, every per-database scope is collected in a single pass over the
        # database list so that each database is visited once. Without it, continue just with dbname.
        if self.autodiscovery:
            collectors = []
            if relations_scopes:
                collectors.append(
                    (
                        '_collect_relations_autodiscovery',
                        functools.partial(self._collect_scopes, relations_scopes, instance_tags),
                    )
                )
            if per_database_metric_scope:
                collectors.append(
                    (
                        '_collect_stat_autodiscovery',
                        functools.partial(self._collect_scopes, per_database_metric_scope, instance_tags),
                    )
                )
            if self._per_database_query_defs:
                collectors.append(('_collect_dynamic_autodiscovery', self._execute_per_database_queries))
            self._collect_metric_autodiscovery(collectors)
        elif per_database_metric_scope:
            metric_scope.extend(per_database_metric_scope)

        for scope in list(metric_scope):
            self._query_scope(scope, instance_tags, False)

        for scope in self._config.custom_metrics:
            self._query_scope(scope, instance_tags, True)

        if dynamic_queries:
            for dynamic_query in dynamic_queries:
                dynamic_query.execute()

    def build_token_provider(self) -> TokenProvider:
        if self._config.aws.managed_authentication.enabled:
            return AWSTokenProvider(
                host=self._config.host,
                port=self._config.port,
                username=self._config.username,
                region=self._config.aws.region,
                role_arn=self._config.aws.managed_authentication.role_arn,
            )
        elif self._config.azure.managed_authentication.enabled:
            auth_type = self._config.azure.managed_authentication.auth_type
            return AzureTokenProvider(
                auth_type=auth_type,
                client_id=self._config.azure.managed_authentication.client_id,
                tenant_id=self._config.azure.managed_authentication.tenant_id,
                identity_scope=self._config.azure.managed_authentication.identity_scope,
            )
        else:
            return None

    def build_connection_args(self) -> PostgresConnectionArgs:
        if self._config.host == 'localhost' and self._config.password == '':
            return PostgresConnectionArgs(
                application_name=self._config.application_name,
                username=self._config.username,
            )
        else:
            return PostgresConnectionArgs(
                application_name=self._config.application_name,
                username=self._config.username,
                host=self._config.host,
                port=self._config.port,
                password=self._config.password,
                ssl_mode=self._config.ssl,
                ssl_cert=self._config.ssl_cert,
                ssl_root_cert=self._config.ssl_root_cert,
                ssl_key=self._config.ssl_key,
                ssl_password=self._config.ssl_password,
            )

    def _new_connection(self, dbname):
        # TODO: Keeping this main connection outside of the pool for now to keep existing behavior.
        # We should move this to the pool in the future.
        conn_args = self.build_connection_args()
        kwargs = conn_args.as_kwargs(dbname=dbname)

        # Pass the token_provider as a kwarg so it's available to TokenAwareConnection.connect()
        if self.db_pool.token_provider:
            kwargs["token_provider"] = self.db_pool.token_provider

        conn = TokenAwareConnection.connect(**kwargs)
        try:
            self.db_pool._configure_connection(conn)
        except Exception:
            conn.close()
            raise
        return conn

    def _connect(self):
        """
        Get and memoize connections to instances.
        The connection created here will be persistent. It will not be automatically
        evicted from the connection pool.
        """
        with self.db() as conn:
            self._connection_health_check(conn)

    # Reload pg_settings on a new connection to the main db
    def _load_pg_settings(self, db):
        try:
            with db.cursor() as cursor:
                self.log.debug("Running query [%s]", PG_SETTINGS_QUERY)
                cursor.execute(
                    PG_SETTINGS_QUERY,
                    (
                        "pg_stat_statements.max",
                        "track_activity_query_size",
                        "track_io_timing",
                        "shared_preload_libraries",
                    ),
                )
                rows = cursor.fetchall()
                self.pg_settings.clear()
                for setting in rows:
                    name, val = setting
                    self.pg_settings[name] = val
        except psycopg.Error as err:
            self.log.warning("Failed to query for pg_settings: %s", repr(err))
            self.count(
                "dd.postgres.error",
                1,
                tags=self.tags + ["error:load-pg-settings"] + self._get_debug_tags(),
                hostname=self.reported_hostname,
                raw=True,
            )

    def _get_main_db(self):
        """
        Returns a memoized, persistent psycopg connection to `self.dbname`.
        Threadsafe as long as no transactions are used
        :return: a psycopg connection
        """
        # reload settings for the main DB only once every time the connection is reestablished
        conn = self.db_pool.get_connection(
            self._config.dbname,
            persistent=True,
        )

        return conn

    def _close_db_pool(self):
        self.db_pool.close_all()

    def record_warning(self, code, message):
        # type: (DatabaseConfigurationError, str) -> None
        self._warnings_by_code[code] = message

    def _report_warnings(self):
        messages = self._warnings_by_code.values()
        # Reset the warnings for the next check run
        self._warnings_by_code = {}

        for warning in messages:
            self.warning(warning)

    @property
    def dbms_version(self):
        return payload_pg_version(self.version)

    def _send_database_instance_metadata(self):
        if self.database_identifier not in self._database_instance_emitted:
            event = {
                "host": self.reported_hostname,
                "port": self._config.port,
                "database_instance": self.database_identifier,
                "database_hostname": self.database_hostname,
                "agent_version": self.agent_version,
                "ddagenthostname": self.agent_hostname,
                "dbms": self.dbms,
                "kind": "database_instance",
                "collection_interval": self._config.database_instance_collection_interval,
                'dbms_version': self.dbms_version,
                'integration_version': __version__,
                "tags": self.tag_manager.get_tags(include_internal=False, include_db=False),
                "timestamp": time() * 1000,
                "cloud_metadata": self.cloud_metadata,
                "metadata": {
                    "dbm": self._config.dbm,
                    "connection_host": self._config.host,
                },
            }
            self._database_instance_emitted[self.database_identifier] = event
            self.database_monitoring_metadata(json.dumps(event, default=default_json_event_encoding))

    def debug_stats_kwargs(self, tags=None):
        tags = self.tags + self._get_debug_tags() + (tags or [])
        return {
            'tags': tags,
            "hostname": self.reported_hostname,
        }

    def check(self, _):
        # Resend the initialization event. The submitter will debounce it
        self._submit_initialization_health_event()

        # Tags computed before connecting, used for the service check if an early failure occurs.
        # Recomputed below once the dynamic tags (version, cluster name, etc.) have been set.
        tags = self.tag_manager.get_tags()
        try:
            # Check version
            self._connect()
            # We don't want to cache versions between runs to capture minor updates for metadata
            self.load_version()

            # Check wal_level
            self.wal_level = self._get_wal_level()

            # Add raw version as a tag
            self.tag_manager.set_tag('postgresql_version', self.raw_version, replace=True)

            # Add system identifier as a tag
            if self.system_identifier:
                self.tag_manager.set_tag('system_identifier', str(self.system_identifier), replace=True)

            # Add cluster name if it was set
            if self.cluster_name:
                self.tag_manager.set_tag('postgresql_cluster_name', self.cluster_name, replace=True)

            if self._config.tag_replication_role:
                replication_role = self._get_replication_role()
                self._update_replication_role_tags(replication_role)

            tags = self.tag_manager.get_tags()
            self._send_database_instance_metadata()

            self.log.debug("Running check against version %s: is_aurora: %s", str(self.version), str(self.is_aurora))
            self._emit_running_metric()

            if not self._config.only_custom_queries:
                self._collect_stats(tags)
                if not self.is_cancelled:
                    self.run_async_jobs(tags)
                if self._config.collect_wal_metrics is True:
                    # collect wal metrics for pg < 10 only when explicitly enabled
                    # (requires local filesystem access to the WAL directory)
                    self._collect_wal_metrics()

            if self._query_manager.queries:
                self._query_manager.executor = functools.partial(self.execute_query_raw, db=self.db)
                self._query_manager.execute(extra_tags=tags)

        except Exception as e:
            self.log.exception("Unable to collect postgres metrics.")
            self._clean_state()
            message = 'Error establishing connection to postgres://{}:{}/{}, error is {}'.format(
                self._config.host, self._config.port, self._config.dbname, str(e)
            )
            self.service_check(
                self.SERVICE_CHECK_NAME,
                AgentCheck.CRITICAL,
                tags=tags,
                message=message,
                hostname=self.reported_hostname,
                raw=True,
            )

            raise e
        else:
            self.service_check(
                self.SERVICE_CHECK_NAME,
                AgentCheck.OK,
                tags=tags,
                hostname=self.reported_hostname,
                raw=True,
            )
        finally:
            # Add the warnings saved during the execution of the check
            self._report_warnings()
            # Periodically run setup diagnostics (gated by automatic_diagnostics.interval)
            self._run_automatic_diagnostics()

    def _run_automatic_diagnostics(self):
        if not self._config.automatic_diagnostics.enabled:
            return
        now = time()
        if now - self._last_automatic_diagnostics_run < self._config.automatic_diagnostics.interval:
            return
        self._last_automatic_diagnostics_run = now
        try:
            self.diagnosis.clear()
            run_diagnostics(self)
            self.health.submit_diagnoses()
        except Exception as e:
            self.log.exception("Error during automatic diagnostics: %s", e)
        finally:
            self.log.info("Automatic diagnostics completed")
