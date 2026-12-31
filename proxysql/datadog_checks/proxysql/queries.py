# (C) Datadog, Inc. 2020-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections.abc import Iterable

STATS_MYSQL_GLOBAL = {
    'name': 'stats_mysql_global',
    'query': 'SELECT * FROM stats_mysql_global',
    'columns': [
        {
            'name': 'Variable_Name',
            'type': 'match',
            'source': 'Variable_Value',
            'items': {
                # the total uptime of ProxySQL in seconds
                'ProxySQL_Uptime': {'name': 'uptime', 'type': 'gauge'},
                # memory used by the embedded SQLite
                'SQLite3_memory_bytes': {'name': 'memory.sqlite3_memory_bytes', 'type': 'gauge'},
                # provides a count of how many client connection are currently processing a transaction
                'Active_Transactions': {'name': 'active_transactions', 'type': 'gauge'},
                # client failed connections (or closed improperly)
                'Client_Connections_aborted': {'name': 'client.connections_aborted', 'type': 'rate'},
                # client connections that are currently connected
                'Client_Connections_connected': {'name': 'client.connections_connected', 'type': 'gauge'},
                # total number of client connections created
                'Client_Connections_created': {'name': 'client.connections_created', 'type': 'rate'},
                # backend failed connections (or closed improperly)
                'Server_Connections_aborted': {'name': 'server.connections_aborted', 'type': 'rate'},
                # backend connections that are currently connected
                'Server_Connections_connected': {'name': 'server.connections_connected', 'type': 'gauge'},
                # total number of backend connections created
                'Server_Connections_created': {'name': 'server.connections_created', 'type': 'rate'},
                # number of client connections that are currently handled by the main worker threads. If ProxySQL
                # isn't running with "--idle-threads", Client_Connections_non_idle is always equal to
                # "Client_Connections_connected"
                'Client_Connections_non_idle': {'name': 'client.connections_non_idle', 'type': 'gauge'},
                # time spent making network calls to communicate with the backends
                'Backend_query_time_nsec': {
                    'name': 'backend.query_time_pct',
                    'type': 'temporal_percent',
                    'scale': 'nanosecond',
                },
                # buffers related to backend connections if "fast_forward" is used, 0 means fast_forward is not used
                'mysql_backend_buffers_bytes': {'name': 'mysql.backend_buffers_bytes', 'type': 'gauge'},
                # buffers related to frontend connections (read/write buffers and other queues)
                'mysql_frontend_buffers_bytes': {'name': 'mysql.frontend_buffers_bytes', 'type': 'gauge'},
                # other memory used by ProxySQL to handle MySQL Sessions
                'mysql_session_internal_bytes': {'name': 'mysql.session_internal_bytes', 'type': 'gauge'},
                # number of MySQL Thread workers i.e. "mysql-threads"
                'MySQL_Thread_Workers': {'name': 'mysql.thread_workers', 'type': 'gauge'},
                # The number of monitor threads. By default it is twice the number of worker threads, initially
                # capped to 16 yet more threads will be created checks are being queued. Monitor threads perform
                # blocking network operations and do not consume much CPU
                'MySQL_Monitor_Workers': {'name': 'mysql.monitor_workers', 'type': 'gauge'},
                # number of requests where a connection was already available in the connection pool
                'ConnPool_get_conn_success': {'name': 'pool.conn_success', 'type': 'rate'},
                # number of requests where a connection was not available in the connection pool and either: a new
                # connection had to be created or no backend was available
                'ConnPool_get_conn_failure': {'name': 'pool.conn_failure', 'type': 'rate'},
                # number of connections that a MySQL Thread obtained from its own local connection pool cache.
                # This value tends to be large only when there is high concurrency.
                'ConnPool_get_conn_immediate': {'name': 'pool.conn_immediate', 'type': 'rate'},
                # the total number of client requests / statements executed
                'Questions': {'name': 'questions', 'type': 'rate'},
                # the total number of queries with an execution time greater than mysql-long_query_time milliseconds
                'Slow_queries': {'name': 'slow_queries', 'type': 'rate'},
                # memory used by the connection pool to store connections metadata
                'ConnPool_memory_bytes': {'name': 'pool.memory_bytes', 'type': 'gauge'},
                # the total number of prepared statements that are in use by clients
                'Stmt_Client_Active_Total': {'name': 'client.statements.active_total', 'type': 'gauge'},
                # this variable tracks the number of unique prepared statements currently in use by clients
                'Stmt_Client_Active_Unique': {'name': 'client.statements.active_unique', 'type': 'gauge'},
                # the total number of prepared statements currently available across all backend connections
                'Stmt_Server_Active_Total': {'name': 'server.statements.active_total', 'type': 'gauge'},
                # the number of unique prepared statements currently available across all backend connections
                'Stmt_Server_Active_Unique': {'name': 'server.statements.active_unique', 'type': 'gauge'},
                # this is the number of global prepared statements for which proxysql has metadata
                'Stmt_Cached': {'name': 'statements.cached', 'type': 'gauge'},
                # memory currently used by the query cache
                'Query_Cache_Memory_bytes': {'name': 'query_cache.memory_bytes', 'type': 'gauge'},
                # number of entries currently stored in the query cache
                'Query_Cache_Entries': {'name': 'query_cache.entries', 'type': 'gauge'},
                # number of entries purged by the Query Cache due to TTL expiration
                'Query_Cache_Purged': {'name': 'query_cache.purged', 'type': 'rate'},
                # number of bytes sent into the Query Cache
                'Query_Cache_bytes_IN': {'name': 'query_cache.bytes_in', 'type': 'rate'},
                # number of bytes read from the Query Cache
                'Query_Cache_bytes_OUT': {'name': 'query_cache.bytes_out', 'type': 'rate'},
                # number of read requests
                'Query_Cache_count_GET': {'name': 'query_cache.get.count', 'type': 'rate'},
                # number of successful read requests
                'Query_Cache_count_GET_OK': {'name': 'query_cache.get_ok.count', 'type': 'rate'},
                # number of write requests
                'Query_Cache_count_SET': {'name': 'query_cache.set.count', 'type': 'rate'},
                # the time spent inside the Query Processor to determine what action needs to be taken with the
                # query (internal module)
                'Query_Processor_time_nsec': {
                    'name': 'query_processor_time_pct',
                    'type': 'temporal_percent',
                    'scale': 'nanosecond',
                },
            },
        },
        {'name': 'Variable_Value', 'type': 'source'},
    ],
}

PGSQL_METRIC_PREFIX = 'pgsql.'

# Variables stats_pgsql_global shares with stats_mysql_global, reported per protocol. ProxySQL_Uptime and
# SQLite3_memory_bytes are left out: both tables report the same process-wide value, already collected for MySQL.
STATS_PGSQL_GLOBAL_SHARED_VARIABLES = (
    'Active_Transactions',
    'Client_Connections_aborted',
    'Client_Connections_connected',
    'Client_Connections_created',
    'Client_Connections_non_idle',
    'Server_Connections_aborted',
    'Server_Connections_connected',
    'Server_Connections_created',
    'ConnPool_memory_bytes',
    'Stmt_Client_Active_Total',
    'Stmt_Client_Active_Unique',
    'Stmt_Server_Active_Total',
    'Stmt_Server_Active_Unique',
    'Stmt_Cached',
    'Query_Cache_Memory_bytes',
    'Query_Cache_Entries',
    'Query_Cache_Purged',
    'Query_Cache_bytes_IN',
    'Query_Cache_bytes_OUT',
    'Query_Cache_count_GET',
    'Query_Cache_count_GET_OK',
    'Query_Cache_count_SET',
)

STATS_PGSQL_GLOBAL = {
    'name': 'stats_pgsql_global',
    'query': 'SELECT * FROM stats_pgsql_global',
    'columns': [
        {
            'name': 'Variable_Name',
            'type': 'match',
            'source': 'Variable_Value',
            'items': {
                **{
                    variable: {
                        **STATS_MYSQL_GLOBAL['columns'][0]['items'][variable],
                        'name': PGSQL_METRIC_PREFIX + STATS_MYSQL_GLOBAL['columns'][0]['items'][variable]['name'],
                    }
                    for variable in STATS_PGSQL_GLOBAL_SHARED_VARIABLES
                },
                # client connections rejected because the user reached its max_connections
                'Access_Denied_Max_User_Connections': {
                    'name': 'pgsql.access_denied.max_user_connections',
                    'type': 'rate',
                },
                # client connections rejected because ProxySQL reached pgsql-max_connections
                'Access_Denied_Max_Connections': {'name': 'pgsql.access_denied.max_connections', 'type': 'rate'},
                # client connections rejected because of a wrong password
                'Access_Denied_Wrong_Password': {'name': 'pgsql.access_denied.wrong_password', 'type': 'rate'},
                'Commit': {'name': 'pgsql.commit', 'type': 'rate'},
                'Rollback': {'name': 'pgsql.rollback', 'type': 'rate'},
                # requests for a backend connection made to the connection pool, and how many it served
                'PgHGM_pgconnpoll_get': {'name': 'pgsql.connpool.get', 'type': 'rate'},
                'PgHGM_pgconnpoll_get_ok': {'name': 'pgsql.connpool.get_ok', 'type': 'rate'},
                # backend connections returned to, destroyed by, and reset by the connection pool
                'PgHGM_pgconnpoll_push': {'name': 'pgsql.connpool.push', 'type': 'rate'},
                'PgHGM_pgconnpoll_destroy': {'name': 'pgsql.connpool.destroy', 'type': 'rate'},
                'PgHGM_pgconnpoll_reset': {'name': 'pgsql.connpool.reset', 'type': 'rate'},
                'PgSQL_Monitor_connect_check_OK': {'name': 'pgsql.monitor.connect_check_ok', 'type': 'rate'},
                'PgSQL_Monitor_connect_check_ERR': {'name': 'pgsql.monitor.connect_check_err', 'type': 'rate'},
                'PgSQL_Monitor_ping_check_OK': {'name': 'pgsql.monitor.ping_check_ok', 'type': 'rate'},
                'PgSQL_Monitor_ping_check_ERR': {'name': 'pgsql.monitor.ping_check_err', 'type': 'rate'},
                'pgsql_backend_buffers_bytes': {'name': 'pgsql.backend_buffers_bytes', 'type': 'gauge'},
                'pgsql_frontend_buffers_bytes': {'name': 'pgsql.frontend_buffers_bytes', 'type': 'gauge'},
                'pgsql_session_internal_bytes': {'name': 'pgsql.session_internal_bytes', 'type': 'gauge'},
                'PgSQL_Thread_Workers': {'name': 'pgsql.thread_workers', 'type': 'gauge'},
            },
        },
        {'name': 'Variable_Value', 'type': 'source'},
    ],
}

STATS_COMMAND_COUNTERS = {
    'name': 'stats_mysql_commands_counters',
    'query': 'SELECT Command, Total_time_us, Total_cnt, cnt_100us, cnt_500us, cnt_1ms, cnt_5ms, cnt_10ms, '
    'cnt_50ms, cnt_100ms, cnt_500ms, cnt_1s, cnt_5s, cnt_10s, cnt_INFs FROM '
    'stats_mysql_commands_counters',
    'columns': [
        # the type of SQL command that has been executed. Examples: FLUSH, INSERT, KILL, SELECT FOR UPDATE, etc.
        {'name': 'sql_command', 'type': 'tag'},
        # the total time spent executing commands of that type, in microseconds
        {'name': 'performance.command.total_time_pct', 'type': 'temporal_percent', 'scale': 'microsecond'},
        # the total number of commands of that type executed
        {'name': 'performance.command.total_count', 'type': 'monotonic_count'},
        # the total number of commands of the given type which executed within the specified time limit and the
        # previous one. For example, cnt_500us is the number of commands which executed within 500 microseconds,
        # but more than 100 microseconds (because there's also a cnt_100us field). cnt_INFs is the number of
        # commands whose execution exceeded 10 seconds.
        {'name': 'performance.command.cnt_100us', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_500us', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_1ms', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_5ms', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_10ms', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_50ms', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_100ms', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_500ms', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_1s', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_5s', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_10s', 'type': 'monotonic_count'},
        {'name': 'performance.command.cnt_infs', 'type': 'monotonic_count'},
    ],
}

STATS_MYSQL_CONNECTION_POOL = {
    'name': 'stats_mysql_connection_pool',
    # Need explicit selections as some columns are unusable.
    'query': 'SELECT hostgroup, srv_host, srv_port, status, ConnUsed, ConnFree, ConnOK, ConnERR, Queries, '
    'Bytes_data_sent, Bytes_data_recv, (Latency_us/1000.0) as Latency_ms, Latency_us FROM stats_mysql_connection_pool',
    'columns': [
        # the hostgroup in which the backend server belongs. Note that a single backend server can belong to more
        # than one hostgroup
        {'name': 'hostgroup', 'type': 'tag'},
        # the TCP endpoint on which the mysqld backend server is listening for connections
        {'name': 'srv_host', 'type': 'tag'},
        {'name': 'srv_port', 'type': 'tag'},
        # the status of the backend server. Can be ONLINE, SHUNNED, OFFLINE_SOFT, OFFLINE_HARD, SHUNNED_REPLICATION_LAG
        # see https://github.com/sysown/proxysql/wiki/Main-(runtime)#mysql_servers and
        # https://github.com/sysown/proxysql/blob/v2.x/include/proxysql_structs.h#L13-L19
        {
            'name': 'backend.status',
            'type': 'service_check',
            'status_map': {
                'ONLINE': 'OK',
                'SHUNNED': 'CRITICAL',
                'OFFLINE_SOFT': 'WARNING',
                'OFFLINE_HARD': 'CRITICAL',
                'SHUNNED_REPLICATION_LAG': 'CRITICAL',
            },
        },
        # how many connections are currently used by ProxySQL for sending queries to the backend server
        {'name': 'pool.connections_used', 'type': 'gauge'},
        # how many connections are currently free. They are kept open in order to minimize the time cost of sending
        # a query to the backend server
        {'name': 'pool.connections_free', 'type': 'gauge'},
        # how many connections were established successfully.
        {'name': 'pool.connections_ok', 'type': 'rate'},
        # how many connections weren't established successfully.
        {'name': 'pool.connections_error', 'type': 'rate'},
        # the number of queries routed towards this particular backend server
        {'name': 'pool.queries', 'type': 'rate'},
        # the amount of data sent to the backend. This does not include metadata (packets' headers)
        {'name': 'pool.bytes_data_sent', 'type': 'rate'},
        # the amount of data received from the backend. This does not include metadata (packets' headers,
        # OK/ERR packets, fields' description, etc)
        {'name': 'pool.bytes_data_recv', 'type': 'rate'},
        # the currently ping time in microseconds, as reported from Monitor
        # Latency_ms is a ProxySQL typo fixed in ProxySQL 1.3.3; it has been aptly renamed to Latency_us.
        # See: https://github.com/sysown/proxysql/issues/882
        {'name': 'pool.latency_ms', 'type': 'gauge'},
        # the currently ping time in microseconds, as reported from Monitor
        {'name': 'pool.latency_us', 'type': 'gauge'},
    ],
}

MYSQL_BACKEND_STATUS_QUERY = 'SELECT hostgroup, srv_host, srv_port, status FROM stats_mysql_connection_pool'
PGSQL_BACKEND_STATUS_QUERY = 'SELECT hostgroup, srv_host, srv_port, status FROM stats_pgsql_connection_pool'

# Each backend reports `backend.status.<suffix>` as 1 for its current status and 0 for the others. An unknown status
# reports 0 on all of them and logs a warning; supporting it takes an entry here and its metadata.csv row.
# `all_backends_metrics` counts backends in these same statuses.
MYSQL_BACKEND_STATUSES = {
    'ONLINE': 'online',
    'SHUNNED': 'shunned',
    'SHUNNED_REPLICATION_LAG': 'shunned_replication_lag',
    'OFFLINE_SOFT': 'offline_soft',
    'OFFLINE_HARD': 'offline_hard',
    'SHUNNED_AWS_BGD': 'shunned_aws_bgd',
}
PGSQL_BACKEND_STATUSES = {
    'ONLINE': 'online',
    'SHUNNED': 'shunned',
    'SHUNNED_REPLICATION_LAG': 'shunned_replication_lag',
    'OFFLINE_SOFT': 'offline_soft',
    'OFFLINE_HARD': 'offline_hard',
}

STATS_MYSQL_USERS = {
    'name': 'stats_mysql_users',
    'query': 'SELECT username, frontend_connections, frontend_max_connections FROM stats_mysql_users',
    'columns': [
        {'name': 'username', 'type': 'tag'},
        {'name': 'frontend.user_connections', 'type': 'gauge'},
        {'name': 'frontend.user_max_connections', 'type': 'gauge'},
    ],
}

STATS_MEMORY_METRICS = {
    'name': 'stats_memory_metrics',
    'query': 'SELECT * FROM stats_memory_metrics',
    'columns': [
        {
            'name': 'Variable_Name',
            'type': 'match',
            'source': 'Variable_Value',
            'items': {
                # bytes in physically resident data pages mapped by the allocator
                'jemalloc_resident': {'name': 'memory.jemalloc_resident', 'type': 'gauge'},
                # bytes in pages allocated by the application
                'jemalloc_active': {'name': 'memory.jemalloc_active', 'type': 'gauge'},
                # bytes allocated by the application
                'jemalloc_allocated': {'name': 'memory.jemalloc_allocated', 'type': 'gauge'},
                # bytes in extents mapped by the allocator
                'jemalloc_mapped': {'name': 'memory.jemalloc_mapped', 'type': 'gauge'},
                # bytes dedicated to metadata
                'jemalloc_metadata': {'name': 'memory.jemalloc_metadata', 'type': 'gauge'},
                # bytes in virtual memory mappings that were retained rather than being returned to the OS
                # http://jemalloc.net/jemalloc.3.html
                'jemalloc_retained': {'name': 'memory.jemalloc_retained', 'type': 'gauge'},
                # memory used by the authentication module to store user credentials and attributes
                'Auth_memory': {'name': 'memory.auth_memory', 'type': 'gauge'},
                # memory used to store data related to `stats_mysql_query_digest`
                'query_digest_memory': {'name': 'memory.query_digest_memory', 'type': 'gauge'},
                # ProxySQL 3.x reports query_digest_memory per protocol
                'mysql_query_digest_memory': {'name': 'memory.query_digest_memory', 'type': 'gauge'},
                # Memory used by the stack of the MySQL threads
                'stack_memory_mysql_threads': {'name': 'memory.stack_memory_mysql_threads', 'type': 'gauge'},
                # Memory used by the stack of the admin threads
                'stack_memory_admin_threads': {'name': 'memory.stack_memory_admin_threads', 'type': 'gauge'},
                # Memory used by the stack of the cluster threads
                'stack_memory_cluster_threads': {'name': 'memory.stack_memory_cluster_threads', 'type': 'gauge'},
            },
        },
        {'name': 'Variable_Value', 'type': 'source'},
    ],
}

STATS_MYSQL_BACKENDS = {
    'name': 'stats_mysql_backends',
    'query': 'SELECT  hostgroup, status, COUNT(*) FROM stats_mysql_connection_pool GROUP BY hostgroup, status',
    'columns': [
        {'name': 'hostgroup', 'type': 'tag'},
        {'name': 'status', 'type': 'tag'},
        {'name': 'backends.count', 'type': 'gauge'},
    ],
}


def all_backends_query(statuses: Iterable[str]) -> dict:
    """Return the query that counts the backends of each hostgroup in each of the given statuses."""
    reference_statuses = ' union all '.join(f"select '{status}' as status" for status in statuses)
    return {
        'name': 'stats_mysql_all_backends',
        # Note: this query seems a bit complex, but it's basically:
        #       SELECT  hostgroup, status, COUNT(*) FROM stats_mysql_connection_pool GROUP BY hostgroup, status
        #       The complexity (JOIN, subquery) is only here to always generate a metric (at 0) for all combinations of
        #       status&hostgroup, even when no server exists at the moment in that status & hostgroup.
        #       The joined table is not aliased `stats`: on ProxySQL 3.x, that alias makes the query fail for a
        #       stats-only user with "ambiguous column name: hostgroup".
        'query': f"""
             SELECT refpairs.hostgroup, refpairs.status, count(pool.srv_host) as count
             FROM (
                 SELECT DISTINCT(hostgroup), refstatuses.status
                 FROM stats_mysql_connection_pool
                 JOIN ({reference_statuses}) refstatuses
             ) refpairs
             LEFT JOIN stats_mysql_connection_pool pool
             ON pool.hostgroup=refpairs.hostgroup and pool.status=refpairs.status
             GROUP BY refpairs.hostgroup, refpairs.status;
             """,
        'columns': [
            {'name': 'hostgroup', 'type': 'tag'},
            {'name': 'status', 'type': 'tag'},
            {'name': 'all_backends.count', 'type': 'gauge'},
        ],
    }


STATS_MYSQL_ALL_BACKENDS = all_backends_query(MYSQL_BACKEND_STATUSES)

STATS_MYSQL_QUERY_RULES = {
    'name': 'stats_mysql_query_rules',
    'query': 'SELECT rule_id, hits FROM stats_mysql_query_rules',
    'columns': [{'name': 'rule_id', 'type': 'tag'}, {'name': 'query_rules.rule_hits', 'type': 'rate'}],
}


VERSION_METADATA = {
    'name': 'version_metadata',
    'query': "SELECT variable_value FROM main.global_variables WHERE variable_name='admin-version'",
    'columns': [{'name': 'bad_version', 'type': 'source'}],
    'extras': [
        {
            'name': 'version',
            'source': 'bad_version',
            # Evaluated as python code, the raw version looks like `2.0.8-67-g877cab1e` which is almost semver,
            # that we parse automatically. To submit a semver formatted version, we transform the last hyphen into
            # a plus sign: 2.0.8-67+g877cab1e.
            'expression': "bad_version.replace('-', '+').replace('+', '-', 1)",
            'submit_type': 'metadata',
        }
    ],
}


STATS_PGSQL_MEMORY_METRICS = {
    'name': 'stats_pgsql_memory_metrics',
    'query': "SELECT * FROM stats_memory_metrics WHERE Variable_Name = 'pgsql_query_digest_memory'",
    'columns': [
        {
            'name': 'Variable_Name',
            'type': 'match',
            'source': 'Variable_Value',
            'items': {
                # memory used to store data related to `stats_pgsql_query_digest`
                'pgsql_query_digest_memory': {'name': 'pgsql.memory.query_digest_memory', 'type': 'gauge'},
            },
        },
        {'name': 'Variable_Value', 'type': 'source'},
    ],
}

# A `no such table` error means ProxySQL 2.x or older. On 3.x the tables always exist, and stats_pgsql_global reports
# non-zero values even with nothing configured, but these two have rows as soon as a server or a user is configured.
PGSQL_DETECTION_QUERY = (
    'SELECT (SELECT COUNT(*) FROM stats_pgsql_connection_pool), (SELECT COUNT(*) FROM stats_pgsql_users)'
)


def pgsql_column(column: dict) -> dict:
    if column['type'] in ('tag', 'source'):
        return column
    if column['type'] == 'service_check':
        return {'name': column['name'], 'type': 'source'}
    if column['type'] == 'match':
        return {
            **column,
            'items': {
                variable: {**item, 'name': PGSQL_METRIC_PREFIX + item['name']}
                for variable, item in column['items'].items()
            },
        }
    return {**column, 'name': PGSQL_METRIC_PREFIX + column['name']}


def pgsql_query(query: dict) -> dict:
    """Return the `stats_pgsql_*` counterpart of a query, emitting its metrics under the `pgsql.` prefix."""
    return {
        **query,
        'name': query['name'].replace('stats_mysql_', 'stats_pgsql_'),
        'query': query['query'].replace('stats_mysql_', 'stats_pgsql_'),
        'columns': [pgsql_column(column) for column in query['columns']],
    }


STATS_PGSQL_ALL_BACKENDS = pgsql_query(all_backends_query(PGSQL_BACKEND_STATUSES))
