# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from contextlib import closing, contextmanager

import pymysql
import pymysql.cursors

from datadog_checks.base import AgentCheck, ConfigurationError, is_affirmative
from datadog_checks.base.utils.db import QueryExecutor, QueryManager

from .queries import (
    MYSQL_BACKEND_STATUS_QUERY,
    MYSQL_BACKEND_STATUSES,
    PGSQL_BACKEND_STATUS_QUERY,
    PGSQL_BACKEND_STATUSES,
    PGSQL_DETECTION_QUERY,
    PGSQL_METRIC_PREFIX,
    STATS_COMMAND_COUNTERS,
    STATS_MEMORY_METRICS,
    STATS_MYSQL_ALL_BACKENDS,
    STATS_MYSQL_BACKENDS,
    STATS_MYSQL_CONNECTION_POOL,
    STATS_MYSQL_GLOBAL,
    STATS_MYSQL_QUERY_RULES,
    STATS_MYSQL_USERS,
    STATS_PGSQL_ALL_BACKENDS,
    STATS_PGSQL_GLOBAL,
    STATS_PGSQL_MEMORY_METRICS,
    VERSION_METADATA,
    pgsql_query,
)

ADDITIONAL_METRICS_MAPPING = {
    'command_counters_metrics': STATS_COMMAND_COUNTERS,
    'connection_pool_metrics': STATS_MYSQL_CONNECTION_POOL,
    'users_metrics': STATS_MYSQL_USERS,
    'memory_metrics': STATS_MEMORY_METRICS,
    'backends_metrics': STATS_MYSQL_BACKENDS,
    'all_backends_metrics': STATS_MYSQL_ALL_BACKENDS,
    'query_rules_metrics': STATS_MYSQL_QUERY_RULES,
}

PGSQL_ADDITIONAL_METRICS_MAPPING = {
    'command_counters_metrics': pgsql_query(STATS_COMMAND_COUNTERS),
    'connection_pool_metrics': pgsql_query(STATS_MYSQL_CONNECTION_POOL),
    'users_metrics': pgsql_query(STATS_MYSQL_USERS),
    'memory_metrics': STATS_PGSQL_MEMORY_METRICS,
    'backends_metrics': pgsql_query(STATS_MYSQL_BACKENDS),
    'all_backends_metrics': STATS_PGSQL_ALL_BACKENDS,
    'query_rules_metrics': pgsql_query(STATS_MYSQL_QUERY_RULES),
}


class ProxysqlCheck(AgentCheck):
    SERVICE_CHECK_NAME = "can_connect"
    __NAMESPACE__ = "proxysql"

    # This remapper is used to support legacy Proxysql integration config values
    TLS_CONFIG_REMAPPER = {
        'validate_hostname': {'name': 'tls_validate_hostname'},
    }

    def __init__(self, name, init_config, instances):
        super(ProxysqlCheck, self).__init__(name, init_config, instances)
        self.host = self.instance.get("host", "")
        self.port = int(self.instance.get("port", 0))
        self.user = self.instance.get("username", "")
        self.password = str(self.instance.get("password", ""))

        if not all((self.host, self.port, self.user, self.password)):
            raise ConfigurationError("ProxySQL host, port, username and password are needed")

        self.tls_verify = is_affirmative(self.instance.get('tls_verify', False))

        self.connect_timeout = self.instance.get("connect_timeout", 10)
        self.read_timeout = self.instance.get("read_timeout")

        self.tags = self.instance.get("tags", [])
        self.tags.append("proxysql_server:{}".format(self.host))
        self.tags.append("proxysql_port:{}".format(self.port))

        manager_queries = [STATS_MYSQL_GLOBAL]
        pgsql_queries = [STATS_PGSQL_GLOBAL]
        if self.is_metadata_collection_enabled():
            # Add the query to collect the ProxySQL version
            manager_queries.append(VERSION_METADATA)

        additional_metrics = self.instance.get("additional_metrics", [])
        for additional_group in additional_metrics:
            if additional_group not in ADDITIONAL_METRICS_MAPPING:
                raise ConfigurationError(
                    "There is no additional metric group called '{}' for the ProxySQL integration, it should be one "
                    "of ({})".format(
                        additional_group,
                        ", ".join(ADDITIONAL_METRICS_MAPPING),
                    )
                )
            manager_queries.append(ADDITIONAL_METRICS_MAPPING[additional_group])
            pgsql_queries.append(PGSQL_ADDITIONAL_METRICS_MAPPING[additional_group])
        self.backend_status_metrics = 'connection_pool_metrics' in additional_metrics
        # QueryManager honors this on its own; the collection outside it has to as well.
        self.only_custom_queries = is_affirmative(self.instance.get('only_custom_queries', False))
        self._connection = None
        self._query_manager = QueryManager(self, self.execute_query_raw, queries=manager_queries, tags=self.tags)
        # QueryManager would also load the instance's custom queries, running them twice.
        self.pgsql_query_executor = QueryExecutor(
            self.execute_query_raw, self, queries=pgsql_queries, tags=self.tags, logger=self.log
        )
        self.check_initializations.append(self._query_manager.compile_queries)
        self.check_initializations.append(self.pgsql_query_executor.compile_queries)

    def check(self, _):
        with self.connect() as conn:
            self._connection = conn
            self._query_manager.execute()
            if self.only_custom_queries:
                return
            if self.backend_status_metrics:
                self.submit_backend_statuses(
                    self._query_manager, MYSQL_BACKEND_STATUS_QUERY, '', MYSQL_BACKEND_STATUSES
                )
            if self.pgsql_configured():
                self.pgsql_query_executor.execute()
                if self.backend_status_metrics:
                    self.submit_backend_statuses(
                        self.pgsql_query_executor,
                        PGSQL_BACKEND_STATUS_QUERY,
                        PGSQL_METRIC_PREFIX,
                        PGSQL_BACKEND_STATUSES,
                    )

    def submit_backend_statuses(
        self, executor: QueryExecutor, query: str, prefix: str, statuses: dict[str, str]
    ) -> None:
        try:
            rows = executor.execute_query(query)
        except Exception as e:
            self.log.error('Error querying backend statuses: %s', e)
            return

        for hostgroup, srv_host, srv_port, status in rows:
            if status not in statuses:
                self.log.warning(
                    'Unknown status %s for backend %s:%s in hostgroup %s', status, srv_host, srv_port, hostgroup
                )
            tags = self.tags + [
                'hostgroup:{}'.format(hostgroup),
                'srv_host:{}'.format(srv_host),
                'srv_port:{}'.format(srv_port),
            ]
            for known_status, suffix in statuses.items():
                self.gauge('{}backend.status.{}'.format(prefix, suffix), int(status == known_status), tags=tags)

    def pgsql_configured(self) -> bool:
        try:
            with closing(self._connection.cursor()) as cursor:
                cursor.execute(PGSQL_DETECTION_QUERY)
                row = cursor.fetchone()
        except pymysql.MySQLError as e:
            if 'no such table' in str(e):
                self.log.debug("ProxySQL has no PostgreSQL statistics tables, skipping PostgreSQL metrics")
            else:
                self.log.warning("Could not check whether ProxySQL serves PostgreSQL, skipping its metrics: %s", e)
            return False

        return any(int(count) for count in row or ())

    def execute_query_raw(self, query):
        with closing(self._connection.cursor()) as cursor:
            cursor.execute(query)
            if cursor.rowcount < 1:
                self.log.warning("Failed to fetch records from query: `%s`.", query)
                return []

            return cursor.fetchall()

    @contextmanager
    def connect(self):
        if self.tls_verify:
            self.log.debug("Connecting to ProxySQL via SSL/TLS")
            # If ca_cert is None, will load the default certificates
            ssl_context = self.get_tls_context()
        else:
            self.log.debug("Connecting to ProxySQL without SSL/TLS verification")
            # Passing None uses PyMySQL 1.2+ PREFERRED mode: unverified TLS when supported,
            # falling back to plaintext when the server does not advertise SSL (e.g. ProxySQL 1.4).
            ssl_context = None

        db = None
        try:
            db = pymysql.connect(
                host=self.host,
                user=self.user,
                port=self.port,
                password=self.password,
                connect_timeout=self.connect_timeout,
                read_timeout=self.read_timeout,
                ssl=ssl_context,
            )
            self.log.debug("Connected to ProxySQL")
            yield db
        except Exception:
            self.service_check(self.SERVICE_CHECK_NAME, AgentCheck.CRITICAL, tags=self.tags)
            self.log.exception("Can't connect to ProxySQL")
            raise
        else:
            self.service_check(self.SERVICE_CHECK_NAME, AgentCheck.OK, tags=self.tags)
        finally:
            if db:
                db.close()
