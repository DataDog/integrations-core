# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import re
from collections.abc import Mapping

# We tell the server to not send the stack trace but
# the library leaves the start indication regardless.
STACK_TRACE_LEFTOVER = re.compile(r'\.?\s*Stack trace:\s*$')

_SENSITIVE_HEADER_MARKERS = ('auth', 'token', 'key', 'secret', 'password', 'cookie')

_MISSING_TABLE_MARKERS = (
    'unknown_table',
    'unknown table',
    'unknowntable',
    "doesn't exist",
    'does not exist',
    'no such table',
    'table not found',
    'relation does not exist',
)

_FROM_SYSTEM_TABLE_RE = re.compile(r'\bFROM\s+(?:clusterAllReplicas\([^,]+,\s*)?system\.([A-Za-z0-9_]+)', re.IGNORECASE)


class ErrorSanitizer:
    def __init__(
        self,
        password: str | None = None,
        access_token: str | None = None,
        custom_headers: Mapping[str, str] | None = None,
    ):
        self.password = password or ''
        self.access_token = access_token or ''
        self._secret_values: list[str] = []
        if self.password:
            self._secret_values.append(self.password)
        if self.access_token:
            self._secret_values.append(self.access_token)
        if custom_headers:
            for header_name, header_val in custom_headers.items():
                if header_val and is_sensitive_header(header_name):
                    self._secret_values.append(str(header_val))

    @staticmethod
    def clean(error: str) -> str:
        return STACK_TRACE_LEFTOVER.sub('', error)

    def scrub(self, error: str) -> str:
        scrubbed = error
        for secret in self._secret_values:
            scrubbed = scrubbed.replace(secret, '**********')
        return scrubbed


def is_sensitive_header(name: str) -> bool:
    """Return True if an HTTP header name may carry credentials or secrets."""
    lowered = name.lower()
    return any(marker in lowered for marker in _SENSITIVE_HEADER_MARKERS)


def is_missing_table_error(exc: Exception) -> bool:
    """Return True if an exception indicates a system table is absent on this server.

    Covers ClickHouse (`UNKNOWN_TABLE` / `doesn't exist`) as well as DataFusion /
    Dogbase SQL engines (`table ... not found` / `no such table`).
    """
    lowered = str(exc).lower()
    if any(marker in lowered for marker in _MISSING_TABLE_MARKERS):
        return True
    return 'table' in lowered and 'not found' in lowered


def extract_system_table_name(query: str) -> str | None:
    """Extract the `system.<table>` name from a SQL query, if present."""
    match = _FROM_SYSTEM_TABLE_RE.search(query)
    return match.group(1) if match else None


def compact_query(query: str) -> str:
    return re.sub(r'\n\s+', ' ', query.strip())


# Query used on connect to discover which ClickHouse-compatible system.* tables exist on Dogbase.
SYSTEM_TABLES_DISCOVERY_QUERY = "SELECT name FROM system.tables WHERE database = 'system'"

# Tag added to per-node metrics when collecting from all replicas in single endpoint mode.
CLUSTER_NODE_TAG = 'dogbase_node'

# Tag identifying the cluster this instance belongs to, one level above CLUSTER_NODE_TAG.
CLUSTER_TAG = 'dogbase_cluster'

# The {cluster} macro used by ON CLUSTER DDL. Tried first because it is only ever set when an
# operator deliberately configured a cluster, which makes it the highest-signal source.
CLUSTER_MACRO_QUERY = "SELECT substitution FROM system.macros WHERE macro = 'cluster'"

# Sample clusters shipped in stock ClickHouse configs; excluded so test clusters aren't mislabelled.
BUILTIN_SAMPLE_CLUSTERS = (
    'test_cluster_one_shard_three_replicas_localhost',
    'test_cluster_two_shards',
    'test_cluster_two_shards_internal_replication',
    'test_cluster_two_shards_localhost',
    'test_shard_localhost',
    'test_shard_localhost_secure',
    'test_unavailable_shard',
)

CLUSTER_GROUP_PREFIX = 'all_groups.'

CLUSTER_NAME_QUERY = (
    "SELECT cluster FROM system.clusters "
    "WHERE is_local AND cluster NOT IN ({excluded}) AND NOT startsWith(cluster, '{prefix}') "
    "ORDER BY cluster LIMIT 1".format(
        excluded=', '.join(f"'{name}'" for name in BUILTIN_SAMPLE_CLUSTERS),
        prefix=CLUSTER_GROUP_PREFIX,
    )
)


def quote_string(value: str) -> str:
    """Render a SQL string literal, escaping a cluster name that arrives as server-supplied data."""
    escaped = value.replace('\\', '\\\\').replace("'", "\\'")
    return f"'{escaped}'"


def cluster_all_replicas(cluster: str, table: str) -> str:
    """Reference a system table on every replica of a cluster."""
    return f"clusterAllReplicas({quote_string(cluster)}, system.{table})"


# The node serving the current connection.
CONNECT_NODE_QUERY = "SELECT hostName()"


def cluster_nodes_query(cluster: str) -> str:
    """Query listing every replica of a cluster currently serving traffic, one row per node."""
    return f"SELECT hostName() FROM {cluster_all_replicas(cluster, 'one')} SETTINGS skip_unavailable_shards=1"


HOSTING_TYPE_TAG = 'hosting_type'


class HostingType:
    CLOUD = 'dogbase-cloud'
    SELF_HOSTED = 'self-hosted'
    UNKNOWN = 'unknown'


CLOUD_MODE_QUERY = "SELECT value FROM system.settings WHERE name = 'cloud_mode'"
SHARED_MERGE_TREE_QUERY = "SELECT count() FROM system.table_engines WHERE name = 'SharedMergeTree'"


def cluster_aware_query(base: dict, cluster: str) -> dict:
    """Build a cluster-aware variant that reads all replicas of a cluster and tags each row per node.

    Derives the SELECT list and table from the base query, whose shape is always
    ``SELECT <cols> FROM system.<table>[ <trailing clause>]``.
    """
    select, _, tail = base['query'].partition(' FROM system.')
    table, sep, trailing = tail.partition(' ')
    return {
        'name': base['name'],
        'query': (
            f"{select}, hostName() AS {CLUSTER_NODE_TAG} FROM {cluster_all_replicas(cluster, table)}{sep}{trailing}"
        ),
        'columns': [*base['columns'], {'name': CLUSTER_NODE_TAG, 'type': 'tag'}],
    }


LEADING_DIGITS = re.compile(r'\d+')


def parse_version(version: str) -> list[int]:
    parts = []
    for segment in version.split('.'):
        match = LEADING_DIGITS.match(segment)
        if match is None:
            break
        parts.append(int(match.group()))
    return parts
