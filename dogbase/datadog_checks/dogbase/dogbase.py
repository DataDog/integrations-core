# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from time import time

import clickhouse_connect
from clickhouse_connect.driver import httputil

from datadog_checks.base import AgentCheck
from datadog_checks.base.checks.db import DatabaseCheck
from datadog_checks.base.utils.db import QueryManager
from datadog_checks.base.utils.db.utils import default_json_event_encoding, resolve_db_host
from datadog_checks.base.utils.serialization import json

from . import advanced_queries, queries, utils
from .__about__ import __version__
from .config import build_config, sanitize
from .health import DogbaseHealth, HealthEvent, HealthStatus
from .metadata import DogbaseMetadata
from .parts_and_merges import DogbasePartsAndMerges
from .query_completions import DogbaseQueryCompletions
from .query_errors import DogbaseQueryErrors
from .statement_samples import DogbaseStatementSamples
from .statements import DogbaseStatementMetrics
from .table_metrics import DogbaseTableMetrics
from .utils import (
    CLOUD_MODE_QUERY,
    CLUSTER_MACRO_QUERY,
    CLUSTER_NAME_QUERY,
    CLUSTER_TAG,
    CONNECT_NODE_QUERY,
    HOSTING_TYPE_TAG,
    SHARED_MERGE_TREE_QUERY,
    SYSTEM_TABLES_DISCOVERY_QUERY,
    ErrorSanitizer,
    HostingType,
    cluster_all_replicas,
    cluster_aware_query,
    cluster_nodes_query,
    extract_system_table_name,
)

# Database instance collection interval in seconds (not user-configurable)
DATABASE_INSTANCE_COLLECTION_INTERVAL = 300


class DogbaseCheck(DatabaseCheck):
    DBMS = 'dogbase'

    __NAMESPACE__ = 'dogbase'

    def __init__(self, name, init_config, instances):
        super(DogbaseCheck, self).__init__(name, init_config, instances)

        # Build typed configuration
        config, validation_result = build_config(self)
        self._config = config
        self._validation_result = validation_result

        # Initialize health event handler for DBM
        self.health = DogbaseHealth(self)

        # Log validation warnings (errors will be raised in validate_config)
        for warning in validation_result.warnings:
            self.log.warning(warning)

        # DBM-related properties (computed lazily)
        self._resolved_hostname = None
        self._database_hostname = None
        self._dbms_version = None
        self._cluster_name = None
        self._cluster_name_resolved = False
        self._hosting_type = None
        self._available_system_tables: frozenset[str] | None = None
        self._system_tables_discovered = False

        # Track last emission time for database instance metadata (rate limiting)
        self._database_instance_last_emitted = 0

        self.tag_manager.set_tags_from_list(self._config.tags, replace=True)
        self._add_core_tags()

        self._error_sanitizer = ErrorSanitizer(
            self._config.password,
            access_token=self._config.access_token,
            custom_headers=self._config.custom_headers,
        )
        self.check_initializations.append(self.validate_config)
        self.check_initializations.append(advanced_queries.warm_cache)

        # Submit health event with config validation result
        # Tags are now available so health events will include them
        self._submit_config_health_event()

        # We'll connect on the first check run
        self._client = None

        # Cache query manager per server version and discovered system-table set
        self._query_manager: QueryManager | None = None
        self._query_manager_version: str | None = None
        self._query_manager_tables: frozenset[str] | None = None

        # Shared HTTP connection pool for all Dogbase clients (main + DBM jobs).
        # TLS settings must be baked in here: when pool_mgr is provided to get_client(),
        # clickhouse-connect assigns it immediately and skips its own TLS pool creation,
        # so verify=False would be silently ignored if the pool was created without it.
        self._pool_manager = httputil.get_pool_manager(
            maxsize=8,
            num_pools=4,
            verify=self._config.verify,
            ca_cert=self._config.tls_ca_cert,
        )

        self.statement_metrics: DogbaseStatementMetrics | None = None
        self.statement_samples: DogbaseStatementSamples | None = None
        self.query_completions: DogbaseQueryCompletions | None = None
        self.query_errors: DogbaseQueryErrors | None = None
        self.table_metrics: DogbaseTableMetrics | None = None
        self.metadata: DogbaseMetadata | None = None
        self.parts_and_merges: DogbasePartsAndMerges | None = None
        self._register_async_jobs()

    def _register_async_jobs(self):
        """Build and register the async jobs enabled by this check's configuration."""
        if not self._config.dbm:
            return

        # Query metrics (from system.query_log)
        if self._config.query_metrics.enabled:
            self.statement_metrics = self.register_async_job(DogbaseStatementMetrics(self, self._config.query_metrics))

        # Query samples (from system.processes) and pending async inserts (system.asynchronous_inserts)
        if self._config.query_samples.enabled or self._config.collect_pending_async_inserts.enabled:
            self.statement_samples = self.register_async_job(
                DogbaseStatementSamples(self, self._config.query_samples, self._config.collect_pending_async_inserts)
            )

        # Completed queries and async insert flushes (from system.query_log and system.asynchronous_insert_log)
        if self._config.query_completions.enabled or self._config.collect_async_inserts.enabled:
            self.query_completions = self.register_async_job(
                DogbaseQueryCompletions(self, self._config.query_completions, self._config.collect_async_inserts)
            )

        # Failed queries (from system.query_log)
        if self._config.query_errors.enabled:
            self.query_errors = self.register_async_job(DogbaseQueryErrors(self, self._config.query_errors))

        # Schema metrics (from system.tables and system.view_refreshes)
        if self._config.schema_metrics.enabled:
            self.table_metrics = self.register_async_job(DogbaseTableMetrics(self, self._config.schema_metrics))

        # Schema collection (from system.tables and system.columns)
        if self._config.collect_schemas.enabled:
            self.metadata = self.register_async_job(DogbaseMetadata(self))

        # Parts and merges (from system.parts, merges, mutations, replication_queue)
        if self._config.parts_and_merges.enabled:
            self.parts_and_merges = self.register_async_job(DogbasePartsAndMerges(self, self._config.parts_and_merges))

    def _add_core_tags(self):
        """
        Add tags that should be attached to every metric/event.
        These are core identification tags for the Dogbase instance.
        """
        self.tag_manager.set_tag("server", self._config.server, replace=True)
        self.tag_manager.set_tag("port", str(self._config.port), replace=True)
        self.tag_manager.set_tag("db", self._config.db, replace=True)
        self.tag_manager.set_tag("database_hostname", self.database_hostname, replace=True)
        self.tag_manager.set_tag("database_instance", self.database_identifier, replace=True)

    def validate_config(self):
        """
        Validate the configuration and raise an error if invalid.
        This is called during check initialization.
        """
        from datadog_checks.base import ConfigurationError

        if not self._validation_result.valid:
            for error in self._validation_result.errors:
                self.log.error(str(error))
            if self._validation_result.errors:
                raise ConfigurationError(str(self._validation_result.errors[0]))

    def _submit_config_health_event(self):
        """
        Submit a health event with the configuration validation result.

        This event reports the initialization status to DBM, including:
        - Configuration errors (if any)
        - Configuration warnings (if any)
        - DBM feature enablement status

        Uses a 6-hour cooldown to avoid spamming health events.
        """
        try:
            # Determine health status based on validation result
            if not self._validation_result.valid:
                status = HealthStatus.ERROR
            elif self._validation_result.warnings:
                status = HealthStatus.WARNING
            else:
                status = HealthStatus.OK

            self.health.submit_health_event(
                name=HealthEvent.INITIALIZATION,
                status=status,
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
            # Health event submission should not break the check initialization
            self.log.debug("Failed to submit config health event: %s", e)

    def _send_database_instance_metadata(self):
        """Send database instance metadata to the metadata intake."""
        current_time = time()
        if current_time - self._database_instance_last_emitted >= DATABASE_INSTANCE_COLLECTION_INTERVAL:
            metadata = {
                "dbm": self._config.dbm,
                "connection_host": self._config.server,
                "hosting_type": self.hosting_type,
                "single_endpoint_mode": self.is_single_endpoint_mode,
                **self._cluster_topology_metadata(),
            }

            event = {
                "host": self.reported_hostname,
                "port": self._config.port,
                "database_instance": self.database_identifier,
                "database_hostname": self.database_hostname,
                "agent_version": self.agent_version,
                "ddagenthostname": self.agent_hostname,
                "dbms": self.dbms,
                "kind": "database_instance",
                "collection_interval": DATABASE_INSTANCE_COLLECTION_INTERVAL,
                "dbms_version": self.dbms_version,
                "integration_version": __version__,
                "tags": self.tag_manager.get_tags(include_internal=False, include_db=False),
                "timestamp": current_time * 1000,
                "metadata": metadata,
            }

            self._database_instance_last_emitted = current_time
            self.database_monitoring_metadata(json.dumps(event, default=default_json_event_encoding))

    def check(self, _):
        self.connect()
        self._dbms_version = self.select_version()
        self.set_version_metadata(self.dbms_version)
        self._discover_system_tables()

        # Must run before the query manager is built and before the DBM jobs are handed
        # self.tags below, since both snapshot the tag list.
        if self.cluster_name:
            self.tag_manager.set_tag(CLUSTER_TAG, self.cluster_name, replace=True)
        self.tag_manager.set_tag(HOSTING_TYPE_TAG, self.hosting_type, replace=True)

        self._send_database_instance_metadata()

        if (
            self._query_manager is None
            or self._query_manager_version != self.dbms_version
            or self._query_manager_tables != self._available_system_tables
        ):
            self._query_manager = self._build_query_manager()
            self._query_manager_version = self.dbms_version
            self._query_manager_tables = self._available_system_tables
        self._query_manager.execute()

        self.run_async_jobs(self.tags)

    def _discover_system_tables(self) -> None:
        """Discover which ClickHouse-compatible system.* tables exist on this Dogbase instance."""
        if self._system_tables_discovered:
            return
        self._system_tables_discovered = True
        try:
            rows = self.execute_query_raw(SYSTEM_TABLES_DISCOVERY_QUERY)
            discovered = frozenset(str(row[0]) for row in rows if row and row[0])
            if discovered:
                self._available_system_tables = discovered
                self.log.debug('Discovered %d system tables on Dogbase', len(discovered))
            else:
                self._available_system_tables = None
        except Exception as e:
            self.log.debug('Unable to discover system tables; assuming default compatibility: %s', e)
            self._available_system_tables = None

    def has_system_table(self, table_name: str) -> bool:
        """Return True if *table_name* is available under `system.*` (or discovery was inconclusive)."""
        if self._available_system_tables is None:
            return True
        return table_name in self._available_system_tables

    def get_queries(self) -> list[dict]:
        query_list = []
        cluster = self.fanout_cluster_name if self._config.single_endpoint_mode else None

        def pick(query: dict) -> dict:
            """In single endpoint mode, read all replicas and tag each row per node."""
            return cluster_aware_query(query, cluster) if cluster else query

        if self._config.use_legacy_queries:
            query_list.extend(
                [
                    pick(queries.SystemMetrics),
                    pick(queries.SystemEventsToDeprecate),
                    pick(queries.SystemEvents),
                    pick(queries.SystemAsynchronousMetrics),
                    queries.SystemParts,
                    queries.SystemReplicas,
                    queries.SystemDictionaries,
                ]
            )

        if self._config.use_advanced_queries:
            query_list.extend(
                [
                    pick(advanced_queries.SystemMetrics),
                    pick(advanced_queries.SystemEvents),
                    pick(advanced_queries.SystemAsynchronousMetrics),
                ]
            )
            if self.version_ge('21.3') or (
                self._available_system_tables is not None and 'errors' in self._available_system_tables
            ):
                query_list.append(pick(advanced_queries.SystemErrors))

        if self._available_system_tables is not None:
            filtered = []
            for q in query_list:
                table_name = extract_system_table_name(q['query'])
                if table_name and not self.has_system_table(table_name):
                    self.log.debug(
                        'Skipping metric query %s because system.%s is not present on this Dogbase instance',
                        q.get('name', '<unnamed>'),
                        table_name,
                    )
                    continue
                filtered.append(q)
            return filtered

        return query_list

    def _build_query_manager(self) -> QueryManager:
        query_manager = QueryManager(
            self,
            self.execute_query_raw,
            queries=self.get_queries(),
            tags=self.tags,
            error_handler=self._error_sanitizer.clean,
        )
        query_manager.compile_queries()

        return query_manager

    def select_version(self) -> str:
        try:
            version = self._client.command('SELECT version()', use_database=False)
            return str(version) if version else 'unknown'
        except Exception as e:
            self.log.debug('Unable to query Dogbase server version: %s', e)
            return 'unknown'

    @AgentCheck.metadata_entrypoint
    def set_version_metadata(self, version: str):
        if not version or version == 'unknown':
            return
        numeric_parts = utils.parse_version(version)
        if not numeric_parts:
            return
        # ClickHouse-style calver starts with a 2-digit year (18+), whereas Dogbase/DEN
        # custom builds may report semver (e.g. 0.4.1 or 1.2.0-preview).
        if numeric_parts[0] >= 18:
            version_parts = dict(zip(('year', 'major', 'minor', 'patch'), version.split('.')))
            self.set_metadata('version', version, scheme='parts', final_scheme='calver', part_map=version_parts)
        else:
            version_parts = dict(zip(('major', 'minor', 'patch'), version.split('.')))
            self.set_metadata('version', version, scheme='parts', final_scheme='semver', part_map=version_parts)

    def execute_query_raw(self, query):
        return self._client.query(query).result_rows

    def _get_debug_tags(self):
        """Return debug tags for metrics"""
        return ['server:{}'.format(self._config.server)]

    @property
    def reported_hostname(self) -> str | None:
        if self._resolved_hostname is None:
            if self._config.reported_hostname:
                self._resolved_hostname = self._config.reported_hostname
            else:
                self._resolved_hostname = resolve_db_host(self._config.server)
        return self._resolved_hostname

    @property
    def database_hostname(self) -> str:
        if self._database_hostname is None:
            self._database_hostname = resolve_db_host(self._config.server)
        return self._database_hostname

    @property
    def cluster_name(self) -> str | None:
        """The cluster this instance belongs to, or None when it cannot be determined.

        Requires a live client, so this resolves on the first check run rather than at
        init. The "not found" outcome is cached too: a deployment without a cluster
        should not re-query on every run.
        """
        if not self._cluster_name_resolved:
            self._cluster_name = self._resolve_cluster_name()
            self._cluster_name_resolved = True
        return self._cluster_name

    def _resolve_cluster_name(self) -> str | None:
        for query in (CLUSTER_MACRO_QUERY, CLUSTER_NAME_QUERY):
            try:
                rows = self.execute_query_raw(query)
            except Exception as e:
                self.log.debug('Unable to resolve cluster name with %r: %s', query, e)
                continue
            if rows and rows[0] and rows[0][0]:
                return str(rows[0][0])
        # Deliberately no 'default' fallback: an absent tag is better than a wrong one.
        self.log.debug('No Dogbase cluster name found; %s tag will not be emitted', CLUSTER_TAG)
        return None

    @property
    def fanout_cluster_name(self) -> str | None:
        """The cluster to fan out over with clusterAllReplicas, or None when there is none to use.

        'default' is only guessed when the deployment is not known to be self-hosted, since Cloud
        always uses that name. A self-hosted cluster is named arbitrarily, so None is returned
        instead and callers fall back to the local system table.
        """
        if self.cluster_name:
            return self.cluster_name
        return None if self.hosting_type == HostingType.SELF_HOSTED else 'default'

    def _cluster_topology_metadata(self) -> dict:
        """The cluster node inventory, for the database_instance payload.

        Keys are omitted rather than reported empty, so a failed query never claims a cluster has
        no nodes.
        """
        metadata = {}
        if self.cluster_name:
            metadata["cluster_name"] = self.cluster_name
        connect_node = self._resolve_connect_node()
        if connect_node:
            metadata["connect_node"] = connect_node
        nodes = self._resolve_cluster_nodes(connect_node)
        if nodes:
            metadata["nodes"] = nodes
        return metadata

    def _resolve_connect_node(self) -> str | None:
        """The name of the node serving this connection, or None when it cannot be read."""
        try:
            rows = self.execute_query_raw(CONNECT_NODE_QUERY)
        except Exception as e:
            self.log.debug('Unable to read the connected node name: %s', e)
            return None
        return str(rows[0][0]) if rows and rows[0] and rows[0][0] else None

    def _resolve_cluster_nodes(self, connect_node: str | None) -> list[str]:
        """Sorted, de-duplicated cluster node names, or an empty list when they cannot be determined.

        A point-in-time observation rather than a steady-state count: replicas are replaced
        make-before-break, so old and new both answer while the old one drains.
        """
        cluster = self.fanout_cluster_name
        if not cluster:
            return [connect_node] if connect_node else []
        try:
            rows = self.execute_query_raw(cluster_nodes_query(cluster))
        except Exception as e:
            self.log.debug('Unable to enumerate the nodes of cluster %r: %s', cluster, e)
            return []
        return sorted({str(row[0]) for row in rows if row and row[0]})

    @property
    def hosting_type(self) -> str:
        """Whether this instance is Dogbase Cloud or self-hosted, cached after the first check run."""
        if self._hosting_type is None:
            self._hosting_type = self._resolve_hosting_type()
        return self._hosting_type

    def _resolve_hosting_type(self) -> str:
        """Detect managed Dogbase Cloud vs self-hosted deployments."""
        version_lower = (self.dbms_version or '').lower()
        if 'dogbase' in version_lower or 'den' in version_lower:
            return HostingType.CLOUD

        cloud_mode = self._probe_cloud_mode()
        shared_merge_tree = self._probe_shared_merge_tree()
        self.log.debug('Hosting type signals: cloud_mode=%s, shared_merge_tree=%s', cloud_mode, shared_merge_tree)

        if cloud_mode is False or shared_merge_tree is False:
            return HostingType.SELF_HOSTED
        if cloud_mode and shared_merge_tree:
            return HostingType.CLOUD
        return HostingType.UNKNOWN

    def _probe_cloud_mode(self) -> bool | None:
        """Whether the server reports cloud_mode enabled, or None when the probe failed."""
        try:
            rows = self.execute_query_raw(CLOUD_MODE_QUERY)
            if not rows or not rows[0]:
                return False
            return str(rows[0][0]) not in ('', '0')
        except Exception as e:
            self.log.debug('Unable to read the cloud_mode setting: %s', e)
            return None

    def _probe_shared_merge_tree(self) -> bool | None:
        """Whether the Cloud-only SharedMergeTree engine exists, or None when the probe failed."""
        try:
            rows = self.execute_query_raw(SHARED_MERGE_TREE_QUERY)
            return bool(rows and rows[0] and int(rows[0][0]) > 0)
        except Exception as e:
            self.log.debug('Unable to check for the SharedMergeTree engine: %s', e)
            return None

    @property
    def database_identifier_template(self) -> str:
        return self._config.database_identifier.template

    @property
    def database_identifier_params(self) -> dict:
        return {
            "server": str(self._config.server),
            "port": str(self._config.port),
            "db": str(self._config.db),
        }

    @property
    def dbms_version(self) -> str:
        """Get the Dogbase server version."""
        if self._dbms_version is None:
            return "unknown"
        return self._dbms_version

    @property
    def cloud_metadata(self) -> dict:
        """Get cloud provider metadata if available."""
        # TODO: Populate with cloud metadata when available (e.g., Dogbase Cloud)
        return {}

    @property
    def is_single_endpoint_mode(self):
        """
        Returns True if single endpoint mode is enabled.

        When True, DBM components should use clusterAllReplicas() to query system tables
        across all nodes in the cluster, since replicas are abstracted behind a single
        endpoint (e.g., load balancer or managed service like Dogbase Cloud).
        """
        return self._config.single_endpoint_mode

    def get_system_table(self, table_name):
        """
        Get the appropriate system table reference based on deployment type and overrides.

        Honors `query_log_table` and `processes_table` overrides for Dogbase deployments
        that expose query history or active sessions under different table names.
        Already-qualified `database.table` overrides are returned as-is.
        """
        resolved_name = table_name
        if table_name == 'query_log' and self._config.query_log_table:
            resolved_name = self._config.query_log_table
        elif table_name == 'processes' and self._config.processes_table:
            resolved_name = self._config.processes_table

        if '.' in resolved_name:
            return resolved_name

        if self._config.single_endpoint_mode:
            cluster = self.fanout_cluster_name
            if cluster:
                return cluster_all_replicas(cluster, resolved_name)
        return f"system.{resolved_name}"

    def _build_client_kwargs(self, client_name: str) -> dict:
        """Build common clickhouse-connect client kwargs including Dogbase auth options."""
        compress = self._config.compression if self._config.compression else False
        kwargs = {
            'host': self._config.server,
            'port': self._config.port,
            'database': self._config.db,
            'connect_timeout': self._config.connect_timeout,
            'send_receive_timeout': self._config.read_timeout,
            'secure': self._config.tls_verify,
            'ca_cert': self._config.tls_ca_cert,
            'verify': self._config.verify,
            'client_name': client_name,
            'compress': compress,
            'autogenerate_session_id': False,
            'settings': {},
            'pool_mgr': self._pool_manager,
        }
        # clickhouse-connect rejects combining access_token with username/password.
        if self._config.access_token:
            kwargs['access_token'] = self._config.access_token
        else:
            kwargs['username'] = self._config.username
            kwargs['password'] = self._config.password
        if self._config.custom_headers:
            kwargs['headers'] = dict(self._config.custom_headers)
        return kwargs

    def ping_dogbase(self):
        return self._client.ping()

    def connect(self):
        if self.instance.get('user'):
            self._log_deprecation('_config_renamed', 'user', 'username')
        if self._client is not None:
            self.log.debug('Dogbase client already exists. Pinging Dogbase Server.')
            try:
                if self.ping_dogbase():
                    self.gauge('can_connect', 1, tags=self.tags)
                    return
                else:
                    self.log.debug('Dogbase connection ping failed. Attempting to reconnect')
                    self._client = None
                    self._system_tables_discovered = False
            except Exception as e:
                self.log.debug('Unexpected ping response from Dogbase', exc_info=e)
                self.log.debug('Attempting to reconnect')
                self._client = None
                self._system_tables_discovered = False

        try:
            client = clickhouse_connect.get_client(**self._build_client_kwargs(f'datadog-{self.check_id}'))
        except Exception as e:
            error = 'Unable to connect to Dogbase: {}'.format(
                self._error_sanitizer.clean(self._error_sanitizer.scrub(str(e)))
            )
            self.gauge('can_connect', 0, tags=self.tags)
            raise type(e)(error) from None
        else:
            self.gauge('can_connect', 1, tags=self.tags)
            self._client = client

    def create_dbm_client(self):
        """
        Create a Dogbase client for DBM async jobs.

        Each DBM job gets its own client for isolation, but all clients share
        the same HTTP connection pool for efficiency.
        """
        try:
            return clickhouse_connect.get_client(**self._build_client_kwargs(f'datadog-dbm-{self.check_id}'))
        except Exception as e:
            error = 'Unable to create DBM client: {}'.format(
                self._error_sanitizer.clean(self._error_sanitizer.scrub(str(e)))
            )
            self.log.warning(error)
            raise

    def shutdown(self) -> None:
        """Close the main client and release the shared connection pool."""
        self._query_manager = None
        self.health = None
        if self._client:
            try:
                self._client.close()
            except Exception as e:
                self.log.debug("Error closing main client: %s", e)
            self._client = None

        # urllib3 pool connections are closed automatically once idle, so dropping the manager is
        # enough. The jobs' dedicated clients share it, and they are shut down before this runs.
        self._pool_manager = None

    def version_lt(self, version: str) -> bool:
        """
        Returns True if the current Dogbase server version is less than the compared version, otherwise False.
        """
        # The `latest` version should always be greater than any other
        if version == 'latest':
            return True

        return utils.parse_version(self.dbms_version) < utils.parse_version(version)

    def version_ge(self, version: str) -> bool:
        """
        Returns True if the current Dogbase server version is greater than the compared version, otherwise False.
        """
        # The `latest` version should always be less than any other
        if version == 'latest':
            return False

        return utils.parse_version(self.dbms_version) >= utils.parse_version(version)
