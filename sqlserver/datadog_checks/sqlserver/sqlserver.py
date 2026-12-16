# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations, division

import functools
import time
from collections import defaultdict
from collections.abc import Iterable, Iterator
from typing import Any

from cachetools import TTLCache

from datadog_checks.base import AgentCheck
from datadog_checks.base.checks.db import DatabaseCheck
from datadog_checks.base.config import is_affirmative
from datadog_checks.base.utils.db import QueryExecutor, QueryManager
from datadog_checks.base.utils.db.health import HealthEvent, HealthStatus
from datadog_checks.base.utils.db.utils import (
    TagManager,
    default_json_event_encoding,
    tracked_query,
)
from datadog_checks.base.utils.db.utils import (
    resolve_db_host as agent_host_resolver,
)
from datadog_checks.base.utils.serialization import json
from datadog_checks.sqlserver.activity import SqlserverActivity
from datadog_checks.sqlserver.agent_history import SqlserverAgentHistory
from datadog_checks.sqlserver.config import SQLServerConfig
from datadog_checks.sqlserver.data_observability import SqlServerDataObservability
from datadog_checks.sqlserver.database_metrics import (
    SqlserverAgentMetrics,
    SqlserverAoMetrics,
    SqlserverAvailabilityGroupsMetrics,
    SqlserverAvailabilityReplicasMetrics,
    SqlserverCpuMetrics,
    SqlserverDatabaseBackupMetrics,
    SqlserverDatabaseFilesMetrics,
    SqlserverDatabaseReplicationStatsMetrics,
    SqlserverDatabaseStatsMetrics,
    SqlserverDBFragmentationMetrics,
    SqlserverFciMetrics,
    SqlserverFileStatsMetrics,
    SqlserverIndexUsageMetrics,
    SqlserverMasterFilesMetrics,
    SqlserverOsSchedulersMetrics,
    SqlserverOsTasksMetrics,
    SqlserverPrimaryLogShippingMetrics,
    SqlserverSecondaryLogShippingMetrics,
    SqlserverServerStateMetrics,
    SqlserverTableSizeMetrics,
    SqlserverTempDBFileSpaceUsageMetrics,
    SQLServerXESessionMetrics,
)
from datadog_checks.sqlserver.deadlocks import Deadlocks
from datadog_checks.sqlserver.health import SqlServerHealth
from datadog_checks.sqlserver.metadata import SqlserverMetadata
from datadog_checks.sqlserver.statements import SqlserverStatementMetrics
from datadog_checks.sqlserver.stored_procedures import SqlserverProcedureMetrics
from datadog_checks.sqlserver.utils import (
    Database,
    construct_use_statement,
    parse_sqlserver_major_version,
    parse_sqlserver_year,
    serialize_database_names,
)
from datadog_checks.sqlserver.xe_collection.registry import get_xe_session_handlers

from .config import sanitize

try:
    import datadog_agent  # type: ignore
except ImportError:
    from datadog_checks.base.stubs import datadog_agent

from datadog_checks.sqlserver import metrics
from datadog_checks.sqlserver.__about__ import __version__
from datadog_checks.sqlserver.connection import Connection, SQLConnectionError, split_sqlserver_host_port
from datadog_checks.sqlserver.const import (
    AUTODISCOVERY_QUERY,
    AWS_RDS_HOSTNAME_SUFFIX,
    AZURE_DEPLOYMENT_TYPE_TO_RESOURCE_TYPES,
    AZURE_SERVER_SUFFIX,
    BASE_NAME_QUERY,
    COUNTER_TYPE_QUERY,
    DATABASE_SERVICE_CHECK_NAME,
    DATABASE_SERVICE_CHECK_QUERY,
    DBM_MIGRATED_METRICS,
    INSTANCE_METRICS,
    INSTANCE_METRICS_DATABASE,
    INSTANCE_METRICS_NEWER_2016,
    PERF_AVERAGE_BULK,
    PERF_COUNTER_BULK_COUNT,
    PERF_COUNTER_LARGE_RAWCOUNT,
    PERF_LARGE_RAW_BASE,
    PERF_RAW_LARGE_FRACTION,
    SERVICE_CHECK_NAME,
    STATIC_INFO_ENGINE_EDITION,
    STATIC_INFO_FULL_SERVERNAME,
    STATIC_INFO_INSTANCENAME,
    STATIC_INFO_MAJOR_VERSION,
    STATIC_INFO_RDS,
    STATIC_INFO_SERVERNAME,
    STATIC_INFO_VERSION,
    STATIC_INFO_YEAR,
    VALID_METRIC_TYPES,
    expected_sys_databases_columns,
)
from datadog_checks.sqlserver.diagnose import run_diagnostics
from datadog_checks.sqlserver.metrics import DEFAULT_PERFORMANCE_TABLE, VALID_TABLES
from datadog_checks.sqlserver.utils import (
    is_azure_sql_database,
    set_default_driver_conf,
)

try:
    import adodbapi
except ImportError:
    adodbapi = None

try:
    import pyodbc
except ImportError:
    pyodbc = None

if adodbapi is None and pyodbc is None:
    raise ImportError("adodbapi or pyodbc must be installed to use this check.")

set_default_driver_conf()

KEY_PREFIX = "dbm-sqlserver-"

# What a metric class's `fetch_all_values` hands back: the rows it fetched, in whatever shape that class
# dispatches from, and their column names. Classes that index their own rows return None for the columns.
MetricFetchResult = tuple[Any, list[str] | None]


class SqlserverQueryExecutor(QueryExecutor):
    def execute_query(self, query: str, params: tuple | None = None) -> Iterator[tuple]:
        try:
            return super().execute_query(query, params=params)
        except Exception:
            query_name = next((item.name for item in self.queries if item.query == query), 'database metric query')
            message = (
                f"Failed to collect SQL Server metrics from {query_name}; "
                "some metrics may be missing. See the Agent logs for details."
            )
            if message not in self.submitter.warnings:
                self.submitter.warning(message)
            raise


class SQLServer(DatabaseCheck):
    DBMS = "sqlserver"

    __NAMESPACE__ = "sqlserver"

    HA_SUPPORTED = True

    def __init__(self, name, init_config, instances):
        super(SQLServer, self).__init__(name, init_config, instances)

        self.health = SqlServerHealth(self)

        self.static_info_cache = TTLCache(
            maxsize=100,
            # cache these for a full day
            ttl=60 * 60 * 24,
        )

        self._resolved_hostname = None
        self._database_hostname = None
        self._connection = None
        self.failed_connections = {}
        self.instance_metrics = []
        self.instance_per_type_metrics = defaultdict(set)
        self.do_check = True

        self._config = SQLServerConfig(self.init_config, self.instance, self.log)
        self._initialized_at = int(time.time() * 1000)

        self._cloud_metadata = self._config.cloud_metadata
        self.tag_manager = TagManager(normalizer=lambda tag: self.normalize_tag(tag).lower())
        self.tag_manager.set_tags_from_list(self._config.tags, replace=True)  # Initialize from static config tags

        self.databases = set()
        self.autodiscovery_query = None
        self._ad_last_check = 0
        self._ad_initial_discovery_done = False
        self._index_usage_last_check_ts = 0
        self._sql_counter_types = {}
        self.proc_type_mapping = {"gauge": self.gauge, "rate": self.rate, "histogram": self.histogram}

        # DBM
        self.statement_metrics = None
        self.procedure_metrics = None
        self.sql_metadata = None
        self.activity = None
        self.agent_history = None
        self.deadlocks = None
        self.data_observability = None
        self._register_async_jobs()

        # XE Session Handlers, registered by initialize_xe_session_handlers()
        self.xe_session_handlers = []

        # _database_instance_emitted: limit the collection and transmission of the database instance metadata
        self._database_instance_emitted = TTLCache(
            maxsize=1,
            ttl=self._config.database_instance_collection_interval,
        )  # type: TTLCache
        # Keep a copy of the tags before the internal resource tags are set so they can be used for paths that don't
        # go through the agent internal metrics submission processing those tags
        self.check_initializations.append(self.load_static_information)
        self.check_initializations.append(self.config_checks)
        self.check_initializations.append(self.make_metric_list_to_collect)
        self.check_initializations.append(self.initialize_xe_session_handlers)

        # Query declarations
        self._query_manager = None
        self._database_metrics = None
        self.sqlserver_incr_fraction_metric_previous_values = {}

        self.diagnosis.register(functools.partial(run_diagnostics, self))

        self._submit_initialization_health_event()

    def _register_async_jobs(self):
        """Build and register the async jobs enabled by this check's configuration."""
        if self._config.dbm_enabled:
            self.statement_metrics = self.register_async_job(SqlserverStatementMetrics(self, self._config))
            self.procedure_metrics = self.register_async_job(SqlserverProcedureMetrics(self, self._config))
            self.activity = self.register_async_job(SqlserverActivity(self, self._config))
            self.agent_history = self.register_async_job(SqlserverAgentHistory(self, self._config))
            self.deadlocks = self.register_async_job(Deadlocks(self, self._config))
        if self._config.dbm_enabled or self._config.data_observability.enabled:
            self.sql_metadata = self.register_async_job(SqlserverMetadata(self, self._config))
        if self._config.data_observability.enabled:
            self.data_observability = self.register_async_job(SqlServerDataObservability(self, self._config))

    def initialize_xe_session_handlers(self):
        """Build and register the XE session handlers without starting them"""
        if not self.xe_session_handlers and self._config.dbm_enabled:
            self.xe_session_handlers = get_xe_session_handlers(self, self._config)
            for handler in self.xe_session_handlers:
                self.register_async_job(handler)
            self.log.debug("Initialized %d XE session handlers", len(self.xe_session_handlers))

    def shutdown(self) -> None:
        """Release the resources this check holds for its whole lifetime."""
        self._query_manager = None
        self._database_metrics = None
        self.health = None
        self._connection = None
        self.tag_manager = None
        self.proc_type_mapping = {}
        self.instance_metrics = []

    def config_checks(self):
        if self._config.autodiscovery and self.instance.get("database"):
            self.log.warning(
                "sqlserver `database_autodiscovery` and `database` options defined in same instance - "
                "autodiscovery will take precedence."
            )
        if not self._config.autodiscovery and (
            self._config.autodiscovery_include or self._config.autodiscovery_exclude
        ):
            self.log.warning(
                "Autodiscovery is disabled, autodiscovery_include and autodiscovery_exclude will be ignored"
            )

    def database_monitoring_column_statistics(self, raw_event: str):
        self.event_platform_event(raw_event, "dbm-column-statistics")

    def _submit_initialization_health_event(self):
        try:
            # Handle the config validation result after we've set tags so those tags are included in the health event
            # TODO: Validate the config once it has been refactored
            self.health.submit_health_event(
                name=HealthEvent.INITIALIZATION,
                status=HealthStatus.OK,
                cooldown_time=60 * 60 * 6,  # 6 hours
                data={
                    "initialized_at": self._initialized_at,
                    "instance": sanitize(self.instance),
                },
            )
        except Exception as e:
            self.log.error("Error submitting health event for initialization: %s", e)

    def _new_query_executor(self, queries, executor, extra_tags=None, track_operation_time=False, operation_tags=None):
        tags = self.tag_manager.get_tags() + (extra_tags or [])
        if track_operation_time and operation_tags:
            operations = {query['query']: query['name'] for query in queries}
            execute_query = executor

            def execute_tracked_query(query: str, params: tuple | None = None) -> list[tuple]:
                with tracked_query(self, operation=operations[query], tags=operation_tags):
                    if params is not None:
                        return execute_query(query, params=params)
                    return execute_query(query)

            executor = execute_tracked_query
            track_operation_time = False

        return SqlserverQueryExecutor(
            executor,
            self,
            queries=queries,
            tags=tags,
            hostname=self.reported_hostname,
            track_operation_time=track_operation_time,
        )

    def add_core_tags(self):
        """
        Add tags that should be attached to every metric/event but which require check calculations outside the config.
        """
        self.tag_manager.set_tag("database_hostname", self.database_hostname, replace=True)
        self.tag_manager.set_tag("database_instance", self.database_identifier, replace=True)

    def set_resource_tags(self):
        if self.cloud_metadata.get("gcp") is not None:
            self.tag_manager.set_tag(
                "dd.internal.resource:gcp_sql_database_instance",
                "{}:{}".format(
                    self.cloud_metadata.get("gcp")["project_id"],
                    self.cloud_metadata.get("gcp")["instance_id"],
                ),
                replace=True,
            )
        if self.cloud_metadata.get("aws") is not None:
            self.tag_manager.set_tag(
                "dd.internal.resource:aws_rds_instance",
                self.cloud_metadata.get("aws")["instance_endpoint"],
                replace=True,
            )
        elif AWS_RDS_HOSTNAME_SUFFIX in self.resolved_hostname:
            # allow for detecting if the host is an RDS host, and emit
            # the resource properly even if the `aws` config is unset
            self.tag_manager.set_tag("dd.internal.resource:aws_rds_instance", self.resolved_hostname, replace=True)
            self.cloud_metadata["aws"] = {
                "instance_endpoint": self.resolved_hostname,
            }
        if self.cloud_metadata.get("azure") is not None:
            deployment_type = self.cloud_metadata.get("azure")["deployment_type"]
            name = self.cloud_metadata.get("azure")["name"]
            db_instance = None
            if "sql_database" in deployment_type and self._config.dbm_enabled:
                # azure_sql_server_database resource should be set to {fully_qualified_server_name}/{database_name}
                # for correct resource aliasing
                dbname = self.instance.get("database", "master")
                db_instance = f"{name}/{dbname}"
            # some `deployment_type`s map to multiple `resource_type`s
            resource_types = AZURE_DEPLOYMENT_TYPE_TO_RESOURCE_TYPES.get(deployment_type).split(",")
            for r_type in resource_types:
                if "azure_sql_server_database" in r_type and db_instance:
                    self.tag_manager.set_tag(
                        "dd.internal.resource:{}".format(r_type), "{}".format(db_instance), replace=True
                    )
                else:
                    self.tag_manager.set_tag("dd.internal.resource:{}".format(r_type), "{}".format(name), replace=True)
        # finally, emit a `database_instance` resource for this instance
        self.tag_manager.set_tag(
            "dd.internal.resource:database_instance",
            self.database_identifier,
            replace=True,
        )

    @property
    def host_and_port(self):
        return split_sqlserver_host_port(self.instance.get("host"))

    @property
    def host(self):
        return self.host_and_port[0]

    @property
    def port(self):
        return self.host_and_port[1]

    def resolve_db_host(self):
        if "\\" in self.host:
            # SQL Server instance names are not resolvable, this preserves original fallback behavior prior to v7.79.0
            return datadog_agent.get_hostname()
        return agent_host_resolver(self.host)

    @property
    def cloud_metadata(self):
        return self._cloud_metadata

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
        return self._config.database_identifier.get('template') or '$resolved_hostname'

    @property
    def database_identifier_params(self) -> dict:
        params = {
            'resolved_hostname': self.resolved_hostname,
            'host': str(self.host),
            'port': str(self.port) if self.port is not None else None,
        }
        database = self.instance.get('database', self.connection.DEFAULT_DATABASE if self.connection else None)
        if database is not None:
            params['database'] = database
        if self.resolved_hostname.endswith(AZURE_SERVER_SUFFIX):
            params['azure_name'] = self.resolved_hostname[: -len(AZURE_SERVER_SUFFIX)]
        if self.static_info_cache.get(STATIC_INFO_SERVERNAME) is not None:
            params['server_name'] = self.static_info_cache.get(STATIC_INFO_SERVERNAME)
        if self.static_info_cache.get(STATIC_INFO_INSTANCENAME) is not None:
            params['instance_name'] = self.static_info_cache.get(STATIC_INFO_INSTANCENAME)
        if self.static_info_cache.get(STATIC_INFO_FULL_SERVERNAME) is not None:
            params['full_server_name'] = self.static_info_cache.get(STATIC_INFO_FULL_SERVERNAME)
        return params

    @property
    def database_hostname(self):
        # type: () -> str
        if self._database_hostname is None:
            self._database_hostname = self.resolve_db_host()
        return self._database_hostname

    @property
    def dbms_version(self):
        return "{},{}".format(
            self.static_info_cache.get(STATIC_INFO_VERSION, ""),
            self.static_info_cache.get(STATIC_INFO_ENGINE_EDITION, ""),
        )

    def load_static_information(self):
        engine_edition_reloaded = False
        expected_keys = {
            STATIC_INFO_VERSION,
            STATIC_INFO_MAJOR_VERSION,
            STATIC_INFO_ENGINE_EDITION,
            STATIC_INFO_RDS,
            STATIC_INFO_SERVERNAME,
            STATIC_INFO_INSTANCENAME,
        }
        missing_keys = expected_keys - set(self.static_info_cache.keys())
        if missing_keys:
            with self.connection.open_managed_default_connection(KEY_PREFIX):
                with self.connection.get_managed_cursor(KEY_PREFIX) as cursor:
                    if STATIC_INFO_VERSION not in self.static_info_cache:
                        cursor.execute("select @@version")
                        results = cursor.fetchall()
                        if results and len(results) > 0 and len(results[0]) > 0 and results[0][0]:
                            version = results[0][0]
                            self.static_info_cache[STATIC_INFO_VERSION] = version
                            self.static_info_cache[STATIC_INFO_YEAR] = parse_sqlserver_year(version)
                            if not self.static_info_cache[STATIC_INFO_YEAR]:
                                self.log.warning("failed to parse SQL Server year from version: %s", version)
                        else:
                            self.log.warning("failed to load version static information due to empty results")
                    if STATIC_INFO_MAJOR_VERSION not in self.static_info_cache:
                        cursor.execute("SELECT CAST(ServerProperty('ProductMajorVersion') AS INT) AS MajorVersion")
                        result = cursor.fetchone()
                        if result and result[0] is not None:
                            self.static_info_cache[STATIC_INFO_MAJOR_VERSION] = int(result[0])
                        else:
                            self.log.warning("failed to load version static information due to empty results")
                            # Fallback to trying to parse the major version from the version string
                            if self.static_info_cache[STATIC_INFO_VERSION]:
                                self.static_info_cache[STATIC_INFO_MAJOR_VERSION] = parse_sqlserver_major_version(
                                    self.static_info_cache[STATIC_INFO_VERSION]
                                )
                    if STATIC_INFO_SERVERNAME not in self.static_info_cache:
                        cursor.execute("select CAST(ServerProperty('ServerName') AS VARCHAR) AS ServerName")
                        result = cursor.fetchone()
                        if result:
                            full_servername = result[0]
                            servername = full_servername.split("\\")[0]
                            instancename = (
                                full_servername.split("\\")[1] if len(full_servername.split("\\")) > 1 else None
                            )
                            self.static_info_cache[STATIC_INFO_SERVERNAME] = servername
                            self.static_info_cache[STATIC_INFO_INSTANCENAME] = instancename
                            self.static_info_cache[STATIC_INFO_FULL_SERVERNAME] = full_servername

                            self.tag_manager.set_tag("sqlserver_servername", servername, replace=True, normalize=True)
                            if instancename:
                                self.tag_manager.set_tag(
                                    "sqlserver_instancename", instancename, replace=True, normalize=True
                                )
                        else:
                            self.log.warning("failed to load servername static information due to empty results")

                    if STATIC_INFO_ENGINE_EDITION not in self.static_info_cache:
                        cursor.execute("SELECT CAST(ServerProperty('EngineEdition') AS INT) AS Edition")
                        result = cursor.fetchone()
                        if result:
                            self.static_info_cache[STATIC_INFO_ENGINE_EDITION] = result[0]
                            engine_edition_reloaded = True
                        else:
                            self.log.warning("failed to load version static information due to empty results")
                    if STATIC_INFO_RDS not in self.static_info_cache:
                        cursor.execute("SELECT name FROM sys.databases WHERE name = 'rdsadmin'")
                        result = cursor.fetchone()
                        if result:
                            self.static_info_cache[STATIC_INFO_RDS] = True
                        else:
                            self.static_info_cache[STATIC_INFO_RDS] = False
            # re-initialize resolved_hostname to ensure we take into consideration the egine edition
            # after it's loaded
            if engine_edition_reloaded:
                self._resolved_hostname = None
            # re-initialize database_identifier to ensure we take into consideration any included static information
            self._database_identifier = None
            # re-initialize tags dependent on database_identifier
            self.add_core_tags()
            self.set_resource_tags()

    def debug_tags(self):
        return self.tag_manager.get_tags() + ["agent_hostname:{}".format(self.agent_hostname)]

    def debug_stats_kwargs(self, tags=None):
        tags = tags if tags else []
        return {
            "tags": self.debug_tags() + tags,
            "hostname": self.reported_hostname,
            "raw": True,
        }

    @property
    def connection(self):
        if self._connection is None:
            self.initialize_connection()
        return self._connection

    def initialize_connection(self):
        # Initialize the connection object once
        self._connection = Connection(
            init_config=self.init_config,
            instance_config=self.instance,
            service_check_handler=self.handle_service_check,
        )

    def make_metric_list_to_collect(self):
        # Pre-process the list of metrics to collect
        try:
            if self._config.ignore_missing_database:
                # self.connection.check_database() will try to connect to 'master'.
                # If this is an Azure SQL Database this function will throw.
                # For this reason we avoid calling self.connection.check_database()
                # for this config as it will be a false negative.
                engine_edition = self.static_info_cache.get(STATIC_INFO_ENGINE_EDITION)
                if not is_azure_sql_database(engine_edition):
                    # Do the database exist check that will allow to disable _check as a whole
                    # as otherwise the first call to open_managed_default_connection will throw the
                    # SQLConnectionError.
                    db_exists, context = self.connection.check_database()
                    if not db_exists:
                        self.do_check = False
                        self.log.warning("Database %s does not exist. Disabling checks for this instance.", context)
                        return
            if self.instance.get("stored_procedure") is None:
                with self.connection.open_managed_default_connection(KEY_PREFIX):
                    with self.connection.get_managed_cursor(KEY_PREFIX) as cursor:
                        self.autodiscover_databases(cursor)
                    self._make_metric_list_to_collect(self._config.custom_metrics)
        except SQLConnectionError:
            raise
        except Exception as e:
            self.log.exception("Initialization exception %s", e)

    def handle_service_check(self, status, connection_host, database, message=None, is_default=True):
        disable_generic_tags = self.instance.get("disable_generic_tags", False)
        service_check_tags = [
            "sqlserver_host:{}".format(self.resolved_hostname),
            "db:{}".format(database),
            "connection_host:{}".format(connection_host),
        ]
        if not disable_generic_tags:
            service_check_tags.append("host:{}".format(self.resolved_hostname))
        service_check_tags.extend(self.tag_manager.get_tags())
        service_check_tags = list(set(service_check_tags))

        if status is AgentCheck.OK:
            message = None

        if is_default:
            self.service_check(SERVICE_CHECK_NAME, status, tags=service_check_tags, message=message, raw=True)
        if self._config.autodiscovery and self._config.autodiscovery_db_service_check:
            self.service_check(DATABASE_SERVICE_CHECK_NAME, status, tags=service_check_tags, message=message, raw=True)

    def autodiscover_databases(self, cursor):
        if not self._config.autodiscovery:
            return False

        now = time.time()
        if now - self._ad_last_check > self._config.autodiscovery_interval:
            self.log.info("Performing database autodiscovery")
            query = self._get_autodiscovery_query_cached(cursor)
            cursor.execute(query)
            rows = list(cursor.fetchall())
            if len(rows[0]) == 2:
                all_dbs = {Database(row.name, row.physical_database_name) for row in rows}
            else:
                all_dbs = {Database(row.name) for row in rows}
            excluded_dbs = {d for d in all_dbs if self._config._exclude_patterns.match(d.name)}
            included_dbs = {d for d in all_dbs if self._config._include_patterns.match(d.name)}

            self.log.debug(
                "Autodiscovered databases: %s, excluding: %s, including: %s", all_dbs, excluded_dbs, included_dbs
            )

            # keep included dbs but remove any that were explicitly excluded
            filtered_dbs = all_dbs.intersection(included_dbs) - excluded_dbs

            self.log.debug("Resulting filtered databases: %s", filtered_dbs)
            self._ad_last_check = now
            databases_changed = filtered_dbs != self.databases
            if databases_changed:
                self.log.debug("Databases updated from previous autodiscovery check.")
                if self._ad_initial_discovery_done and self._database_metrics is not None:
                    self.log.info("Invalidating database metrics cache due to database list change.")
                    self._database_metrics = None
                self.databases = filtered_dbs
            self._ad_initial_discovery_done = True
            return databases_changed
        return False

    def _get_autodiscovery_query_cached(self, cursor):
        if self.autodiscovery_query:
            return self.autodiscovery_query
        available_columns = self._get_available_sys_database_columns(cursor, expected_sys_databases_columns)
        self.autodiscovery_query = AUTODISCOVERY_QUERY.format(columns=", ".join(available_columns))
        return self.autodiscovery_query

    def _get_available_sys_database_columns(self, cursor, all_expected_columns):
        # confirm that sys.databases has the expected columns as not all versions of sql server
        # support 'physical_database_name' column. The 'name' column will always be present &
        # will be returned as the first column in the autodiscovery query
        cursor.execute("select top 0 * from sys.databases")
        all_columns = {i[0] for i in cursor.description}
        available_columns = [c for c in all_expected_columns if c in all_columns]
        self.log.debug("found available sys.databases columns: %s", available_columns)
        return available_columns

    def _make_metric_list_to_collect(self, custom_metrics):
        """
        Store the list of metrics to collect by instance_key.
        Will also create and cache cursors to query the db.
        """

        year = self.static_info_cache.get(STATIC_INFO_YEAR)
        metrics_to_collect = []

        # Load instance-level (previously Performance metrics)
        # If several check instances are querying the same server host, it can be wise to turn these off
        # to avoid sending duplicate metrics
        if is_affirmative(self._config.database_metrics_config['instance_metrics']['enabled']):
            common_metrics = list(INSTANCE_METRICS)
            if year and year >= 2016:
                common_metrics.extend(INSTANCE_METRICS_NEWER_2016)
            if not self._config.dbm_enabled:
                common_metrics.extend(DBM_MIGRATED_METRICS)
            if not self.databases:
                # if autodiscovery is enabled, we report metrics from the
                # INSTANCE_METRICS_DATABASE struct below, so do not double report here
                common_metrics.extend(INSTANCE_METRICS_DATABASE)
            self._add_performance_counters(common_metrics, metrics_to_collect, self.tag_manager.get_tags(), db=None)

            # populated through autodiscovery
            if self.databases:
                for db in self.databases:
                    self._add_performance_counters(
                        INSTANCE_METRICS_DATABASE,
                        metrics_to_collect,
                        self.tag_manager.get_tags(),
                        db=db.name,
                        physical_database_name=db.physical_db_name,
                    )

        # Load any custom metrics from conf.d/sqlserver.yaml
        for cfg in custom_metrics:
            sql_counter_type = None
            base_name = None

            custom_tags = self.tag_manager.get_tags() + cfg.get("tags", [])
            cfg["tags"] = custom_tags

            db_table = cfg.get("table", DEFAULT_PERFORMANCE_TABLE)
            if db_table not in VALID_TABLES:
                self.log.error("%s has an invalid table name: %s", cfg["name"], db_table)
                continue

            if cfg.get("database", None) and cfg.get("database") != self.instance.get("database"):
                self.log.debug(
                    "Skipping custom metric %s for database %s, check instance configured for database %s",
                    cfg["name"],
                    cfg.get("database"),
                    self.instance.get("database"),
                )
                continue

            if db_table == DEFAULT_PERFORMANCE_TABLE:
                user_type = cfg.get("type")
                if user_type is not None and user_type not in VALID_METRIC_TYPES:
                    self.log.error("%s has an invalid metric type: %s", cfg["name"], user_type)
                sql_counter_type = None
                try:
                    if user_type is None:
                        sql_counter_type, base_name = self.get_sql_counter_type(cfg["counter_name"])
                except Exception:
                    self.log.warning("Can't load the metric %s, ignoring", cfg["name"], exc_info=True)
                    continue

                metrics_to_collect.append(
                    self.typed_metric(
                        cfg_inst=cfg,
                        table=db_table,
                        base_name=base_name,
                        user_type=user_type,
                        sql_counter_type=sql_counter_type,
                    )
                )

            else:
                for column in cfg["columns"]:
                    metrics_to_collect.append(
                        self.typed_metric(
                            cfg_inst=cfg,
                            table=db_table,
                            base_name=base_name,
                            sql_counter_type=sql_counter_type,
                            column=column,
                        )
                    )

        self.instance_metrics = metrics_to_collect
        self.log.debug("metrics to collect %s", metrics_to_collect)

        # create an organized grouping of metric names to their metric classes. Build it up locally and swap it in
        # at the end so a rebuild drops names that are no longer collected without ever leaving this mapping out of
        # sync with `instance_metrics`.
        per_type_metrics = defaultdict(set)
        for m in metrics_to_collect:
            cls = m.__class__.__name__
            name = m.sql_name or m.column
            self.log.debug("Adding metric class %s named %s", cls, name)

            per_type_metrics[cls].add(name)
            if m.base_name:
                per_type_metrics[cls].add(m.base_name)
        self.instance_per_type_metrics = per_type_metrics

    def _add_performance_counters(self, metrics, metrics_to_collect, tags, db=None, physical_database_name=None):
        if db is not None:
            tags = tags + ["database:{}".format(db)]
        for name, counter_name, instance_name, object_name in metrics:
            try:
                sql_counter_type, base_name = self.get_sql_counter_type(counter_name)
                cfg = {
                    "name": name,
                    "counter_name": counter_name,
                    "instance_name": db or instance_name,
                    "object_name": object_name,
                    "physical_db_name": physical_database_name,
                    "tags": tags,
                }

                metrics_to_collect.append(
                    self.typed_metric(
                        cfg_inst=cfg,
                        table=DEFAULT_PERFORMANCE_TABLE,
                        base_name=base_name,
                        sql_counter_type=sql_counter_type,
                    )
                )
            except SQLConnectionError:
                raise
            except Exception:
                self.log.warning("Can't load the metric %s, ignoring", name, exc_info=True)
                continue

    def get_sql_counter_type(self, counter_name):
        """
        Return the type of the performance counter so that we can report it to
        Datadog correctly
        If the sql_counter_type is one that needs a base (PERF_RAW_LARGE_FRACTION and
        PERF_AVERAGE_BULK), the name of the base counter will also be returned
        """
        cached = self._sql_counter_types.get(counter_name)
        if cached:
            return cached
        with self.connection.get_managed_cursor(KEY_PREFIX) as cursor:
            cursor.execute(COUNTER_TYPE_QUERY, (counter_name,))
            (sql_counter_type,) = cursor.fetchone()
            if sql_counter_type == PERF_LARGE_RAW_BASE:
                self.log.warning("Metric %s is of type Base and shouldn't be reported this way", counter_name)
            base_name = None
            if sql_counter_type in [PERF_AVERAGE_BULK, PERF_RAW_LARGE_FRACTION]:
                # This is an ugly hack. For certains type of metric (PERF_RAW_LARGE_FRACTION
                # and PERF_AVERAGE_BULK), we need two metrics: the metrics specified and
                # a base metrics to get the ratio. There is no unique schema, so we generate
                # the possible candidates, and we look at which ones exist in the db.
                counter_name_lowercase = counter_name.lower()
                # lowercase is used to avoid case sensitivity issues such as base vs. Base or BASE
                candidates = (
                    counter_name_lowercase + " base",
                    counter_name_lowercase.replace("(ms)", "base"),
                    counter_name_lowercase.replace("avg ", "") + " base",
                )
                try:
                    cursor.execute(BASE_NAME_QUERY, candidates)
                    row = cursor.fetchone()
                    if row:
                        base_name = row.counter_name.strip()
                        self.log.debug("Got base metric: %s for metric: %s", base_name, counter_name)
                        self._sql_counter_types[counter_name] = (sql_counter_type, base_name)
                    else:
                        self.log.warning(
                            "Could not get counter_name of base for metric %s with candidates %s",
                            counter_name,
                            candidates,
                        )
                except Exception as e:
                    self.log.warning("Could not get counter_name of base for metric: %s", e)
            else:
                # Counters that need no base counter can be cached right away. Base-requiring counters are only
                # cached once their base is resolved, so a transient lookup failure is retried instead of pinned.
                self._sql_counter_types[counter_name] = (sql_counter_type, base_name)

        return sql_counter_type, base_name

    def typed_metric(self, cfg_inst, table, base_name=None, user_type=None, sql_counter_type=None, column=None):
        """
        Create the appropriate BaseSqlServerMetric object, each implementing its method to
        fetch the metrics properly.
        If a `type` was specified in the config, it is used to report the value
        directly fetched from SQLServer. Otherwise, it is decided based on the
        sql_counter_type, according to microsoft's documentation.
        """
        if table == DEFAULT_PERFORMANCE_TABLE:
            metric_type_mapping = {
                PERF_COUNTER_BULK_COUNT: (self.rate, metrics.SqlSimpleMetric),
                PERF_COUNTER_LARGE_RAWCOUNT: (self.gauge, metrics.SqlSimpleMetric),
                PERF_LARGE_RAW_BASE: (self.gauge, metrics.SqlSimpleMetric),
                PERF_RAW_LARGE_FRACTION: (self.gauge, metrics.SqlFractionMetric),
                PERF_AVERAGE_BULK: (self.gauge, metrics.SqlIncrFractionMetric),
            }
            if user_type is not None:
                # user type overrides any other value
                metric_type = getattr(self, user_type)
                cls = metrics.SqlSimpleMetric

            else:
                metric_type, cls = metric_type_mapping[sql_counter_type]
        else:
            # Lookup metrics classes by their associated table
            metric_type_str, cls = metrics.TABLE_MAPPING[table]
            metric_type = getattr(self, metric_type_str)

        cfg_inst["hostname"] = self.resolved_hostname

        return cls(cfg_inst, base_name, metric_type, column, self.log)

    def _check_connections_by_connecting_to_db(self):
        for db in self.databases:
            if db.name != self.connection.DEFAULT_DATABASE:
                try:
                    self.connection.check_database_conns(db.name)
                except Exception as e:
                    # service_check errors on auto discovered databases should not abort the check
                    self.log.warning("failed service check for auto discovered database: %s", e)

    def _check_connections_by_use_db(self):
        with self.connection.open_managed_default_connection(KEY_PREFIX):
            with self.connection.get_managed_cursor(KEY_PREFIX) as cursor:
                database_names = [db.name for db in self.databases]
                if not database_names:
                    return

                cursor.execute(DATABASE_SERVICE_CHECK_QUERY, (serialize_database_names(database_names),))
                database_access = dict(cursor.fetchall())

                connection_host = self.connection.get_host_with_port()
                for database_name in database_names:
                    if database_access.get(database_name) == 1:
                        self.handle_service_check(AgentCheck.OK, connection_host, database_name, False)
                        continue

                    message = "Database {} connection service check failed: database is not accessible".format(
                        database_name
                    )
                    self.log.warning(message)
                    self.handle_service_check(AgentCheck.CRITICAL, connection_host, database_name, message, False)

    def get_databases(self):
        engine_edition = self.static_info_cache.get(STATIC_INFO_ENGINE_EDITION)
        if not is_azure_sql_database(engine_edition):
            db_names = [d.name for d in self.databases] or [
                self.instance.get('database', self.connection.DEFAULT_DATABASE)
            ]
        else:
            db_names = [self.instance.get('database', self.connection.DEFAULT_DATABASE)]
        return db_names

    def _check_database_conns(self):
        engine_edition = self.static_info_cache.get(STATIC_INFO_ENGINE_EDITION)
        if is_azure_sql_database(engine_edition):
            # On Azure, we can't use a less costly approach.
            self._check_connections_by_connecting_to_db()
        else:
            self._check_connections_by_use_db()

    def check(self, _):
        self._submit_initialization_health_event()

        if self.do_check:
            self.load_static_information()
            # configure custom queries for the check
            if self._query_manager is None:
                # use QueryManager to process custom queries
                self._query_manager = QueryManager(
                    self, self.execute_query_raw, tags=self.tag_manager.get_tags(), hostname=self.reported_hostname
                )
                self._query_manager.compile_queries()
            self._send_database_instance_metadata()

            if self._config.proc:
                self.do_stored_procedure_check()
            else:
                self.collect_metrics()

            if self._config.autodiscovery and self._config.autodiscovery_db_service_check:
                self._check_database_conns()

            self.run_async_jobs(self.tag_manager.get_tags())

        else:
            self.log.debug("Skipping check")

    def _new_database_metric_executor(self, database_metric_class, db_names=None):
        return database_metric_class(
            config=self._config,
            new_query_executor=self._new_query_executor,
            server_static_info=self.static_info_cache,
            execute_query_handler=self.execute_query_raw,
            track_operation_time=True,
            databases=db_names,
        )

    @property
    def _instance_level_database_metrics(self):
        # return the list of database metrics that are collected once at the instance level
        return [
            SqlserverServerStateMetrics,
            SqlserverFileStatsMetrics,
            SqlserverAoMetrics,
            SqlserverAvailabilityGroupsMetrics,
            SqlserverAvailabilityReplicasMetrics,
            SqlserverDatabaseReplicationStatsMetrics,
            SqlserverFciMetrics,
            SqlserverPrimaryLogShippingMetrics,
            SqlserverSecondaryLogShippingMetrics,
            SqlserverOsTasksMetrics,
            SqlserverOsSchedulersMetrics,
            SqlserverCpuMetrics,
            SqlserverMasterFilesMetrics,
            SqlserverDatabaseStatsMetrics,
            SqlserverDatabaseBackupMetrics,
            SqlserverAgentMetrics,
            SQLServerXESessionMetrics,
        ]

    @property
    def _database_level_database_metrics(self):
        # return the list of database metrics that are collected for each database
        return [
            SqlserverTempDBFileSpaceUsageMetrics,
            SqlserverIndexUsageMetrics,
            SqlserverDBFragmentationMetrics,
            SqlserverDatabaseFilesMetrics,
            SqlserverTableSizeMetrics,
        ]

    @property
    def database_metrics(self):
        """
        Initializes dynamic queries which depend on static information loaded from the database
        """
        if self._database_metrics:
            return self._database_metrics

        self._database_metrics = []
        # list of database names to collect metrics for
        autodiscovered_db_names = [d.name for d in self.databases]
        db_names = autodiscovered_db_names or [self.instance.get('database', self.connection.DEFAULT_DATABASE)]

        # instance level metrics
        for database_metric_class in self._instance_level_database_metrics:
            filter_databases = self._config.autodiscovery and database_metric_class in (
                SqlserverFileStatsMetrics,
                SqlserverDatabaseStatsMetrics,
                SqlserverDatabaseBackupMetrics,
            )
            self._database_metrics.append(
                self._new_database_metric_executor(
                    database_metric_class, autodiscovered_db_names if filter_databases else None
                )
            )

        # database level metrics
        for database_metric_class in self._database_level_database_metrics:
            self._database_metrics.append(self._new_database_metric_executor(database_metric_class, db_names))

        self.log.debug("initialized dynamic queries")
        return self._database_metrics

    def log_missing_metric(self, metric_name, year, engine_version):
        if year <= 2012:
            self.log.warning("%s metrics are not supported on version 2012", metric_name)
        else:
            self.log.warning("%s metrics are not supported on Azure engine version: %s", metric_name, engine_version)

    # queries for default integration metrics from the database
    def load_basic_metrics(self, cursor):
        # initiate autodiscovery or if the server was down at check __init__ key could be missing.
        if self.autodiscover_databases(cursor) or not self.instance_metrics:
            self._make_metric_list_to_collect(self._config.custom_metrics)

        instance_results = self._fetch_instance_results(cursor)

        for metric in self.instance_metrics:
            key = metric.__class__.__name__
            if key not in instance_results:
                self.log.warning("No %s metrics found, skipping", str(key))
            else:
                rows, cols = instance_results[key]
                if rows is not None:
                    if key == "SqlIncrFractionMetric":
                        metric.fetch_metric(rows, cols, self.sqlserver_incr_fraction_metric_previous_values)
                    else:
                        metric.fetch_metric(rows, cols)

    def _fetch_instance_results(self, cursor: Any) -> dict[str, MetricFetchResult]:
        """Run the `fetch_all` of every metric class in use, keyed by class name.

        Executing them up front keeps the number of database calls down, and the performance counter classes
        share one call between them because they all read the same snapshot of a table that is expensive to
        scan however few rows are wanted from it.
        """
        instance_results = {}
        engine_edition = self.static_info_cache.get(STATIC_INFO_ENGINE_EDITION, "")
        perf_counter_classes = []
        perf_counter_names = set()

        for cls, metric_names in self.instance_per_type_metrics.items():
            if not metric_names:
                instance_results[cls] = None, None
            elif issubclass(getattr(metrics, cls), metrics.SqlPerfCounterMetric):
                perf_counter_classes.append(cls)
                perf_counter_names.update(metric_names)
            else:
                instance_results[cls] = self._fetch_all_values(cursor, cls, metric_names, engine_edition)

        if perf_counter_classes:
            perf_counter_results = self._fetch_all_values(
                cursor, metrics.SqlPerfCounterMetric.__name__, perf_counter_names, engine_edition
            )
            for cls in perf_counter_classes:
                instance_results[cls] = perf_counter_results

        return instance_results

    def _fetch_all_values(
        self, cursor: Any, cls: str, metric_names: Iterable[str], engine_edition: str
    ) -> MetricFetchResult:
        try:
            db_names = [d.name for d in self.databases] or [
                self.instance.get("database", self.connection.DEFAULT_DATABASE)
            ]
            metric_cls = getattr(metrics, cls)
            with tracked_query(self, operation=metric_cls.OPERATION_NAME):
                return metric_cls.fetch_all_values(
                    cursor,
                    list(metric_names),
                    self.log,
                    databases=db_names,
                    engine_edition=engine_edition,
                )
        except Exception as e:
            self.log.error("Error running `fetch_all` for metrics %s - skipping.  Error: %s", cls, e)
            return None, None

    def collect_metrics(self):
        """Fetch the metrics from all the associated database tables."""
        with self.connection.open_managed_default_connection(KEY_PREFIX):
            if not self._config.only_custom_queries:
                with self.connection.get_managed_cursor(KEY_PREFIX) as cursor:
                    self.load_basic_metrics(cursor)

            # Neither pyodbc nor adodbapi are able to read results of a query if the number of rows affected
            # statement are returned as part of the result set, so we disable for the entire connection
            # this is important mostly for custom_queries or the stored_procedure feature
            # https://docs.microsoft.com/en-us/sql/t-sql/statements/set-nocount-transact-sql
            with self.connection.get_managed_cursor(KEY_PREFIX) as cursor:
                cursor.execute("SET NOCOUNT ON")
            try:
                if not self._config.only_custom_queries:
                    # restore the current database after executing dynamic queries
                    # this is to ensure the current database context is not changed
                    with self.connection.restore_current_database_context(KEY_PREFIX):
                        if self.database_metrics:
                            for database_metric in self.database_metrics:
                                database_metric.execute()

                # reuse the connection for custom queries
                self._query_manager.execute()
            finally:
                with self.connection.get_managed_cursor(KEY_PREFIX) as cursor:
                    cursor.execute("SET NOCOUNT OFF")

    def execute_query_raw(self, query, db=None, params=None, fetch_multiple_results=False):
        with self.connection.get_managed_cursor(KEY_PREFIX) as cursor:
            if db:
                ctx = construct_use_statement(db)
                self.log.debug("changing cursor context via use statement: %s", ctx)
                cursor.execute(ctx)
            if params is not None:
                cursor.execute(query, params)
            else:
                cursor.execute(query)
            if not fetch_multiple_results:
                return cursor.fetchall()

            rows = []
            while True:
                if cursor.description is not None:
                    rows.extend(cursor.fetchall())
                if not cursor.nextset():
                    return rows

    def do_stored_procedure_check(self):
        """
        Fetch the metrics from the stored proc
        """

        proc = self._config.proc
        guardSql = self.instance.get("proc_only_if")

        if (guardSql and self.proc_check_guard(guardSql)) or not guardSql:
            with self.connection.open_managed_default_connection(KEY_PREFIX):
                with self.connection.get_managed_cursor(KEY_PREFIX) as cursor:
                    try:
                        self.log.debug("Calling Stored Procedure : %s", proc)
                        if self.connection.connector == "adodbapi":
                            cursor.callproc(proc)
                        else:
                            # pyodbc does not support callproc; use execute instead.
                            # Reference: https://github.com/mkleehammer/pyodbc/wiki/Calling-Stored-Procedures
                            call_proc = "{{CALL {}}}".format(proc)
                            cursor.execute(call_proc)

                        rows = cursor.fetchall()
                        self.log.debug("Row count (%s) : %s", proc, cursor.rowcount)

                        for row in rows:
                            tags = [] if row.tags is None or row.tags == "" else row.tags.split(",")
                            tags.extend(self.tag_manager.get_tags())

                            if row.type.lower() in self.proc_type_mapping:
                                self.proc_type_mapping[row.type](row.metric, row.value, tags, raw=True)
                            else:
                                self.log.warning(
                                    "%s is not a recognised type from procedure %s, metric %s",
                                    row.type,
                                    proc,
                                    row.metric,
                                )

                    except Exception as e:
                        self.log.warning("Could not call procedure %s: %s", proc, e)
                        raise
        else:
            self.log.info("Skipping call to %s due to only_if", proc)

    def proc_check_guard(self, sql):
        """
        check to see if the guard SQL returns a single column containing 0 or 1
        We return true if 1, else False
        """
        should_run = False
        with self.connection._open_managed_db_connections(self.connection.PROC_GUARD_DB_KEY):
            with self.connection.get_managed_cursor(
                key_prefix=None, db_key=self.connection.PROC_GUARD_DB_KEY
            ) as cursor:
                try:
                    cursor.execute(sql, ())
                    result = cursor.fetchone()
                    should_run = result[0] == 1
                except Exception as e:
                    self.log.error("Failed to run proc_only_if sql %s : %s", sql, e)
        return should_run

    def _send_database_instance_metadata(self):
        if self.database_identifier not in self._database_instance_emitted:
            event = {
                "host": self.reported_hostname,
                "database_instance": self.database_identifier,
                "database_hostname": self.database_hostname,
                "agent_version": self.agent_version,
                "ddagenthostname": self.agent_hostname,
                "dbms": self.dbms,
                "kind": "database_instance",
                "collection_interval": self._config.database_instance_collection_interval,
                "dbms_version": self.dbms_version,
                "integration_version": __version__,
                "tags": self.tag_manager.get_tags(include_internal=False, include_db=False),
                "timestamp": time.time() * 1000,
                "cloud_metadata": self.cloud_metadata,
                "metadata": {
                    "dbm": self._config.dbm_enabled,
                    "connection_host": self._config.connection_host,
                },
            }
            self._database_instance_emitted[self.database_identifier] = event
            self.database_monitoring_metadata(json.dumps(event, default=default_json_event_encoding))
