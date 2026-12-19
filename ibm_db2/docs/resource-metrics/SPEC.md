# IBM Db2 resource and object metrics: SPEC

**Maturity:** Database Monitoring for Db2 Preview.
**Design:** [DESIGN.md](DESIGN.md).

## Purpose and scope

Close gaps in database activity and object monitoring in the standard Db2 integration. Collect database
throughput and resource pressure, index and table activity, and estimates of object size and
table row count. Use the same collection defaults and options as the other Datadog database
integrations where they fit the Db2 measurement. IBM's own tooling collects the same sort and
hash join counters and the same table activity signals.
[IBM database metrics](https://ibm.github.io/dmctop-wiki/Overview/db_overview/) · [IBM table metrics](https://ibm.github.io/dmctop-wiki/IO/table/)

## Decisions

- **`DB2M-1` Database counters, on by default.** Collect the counters at the regular check cadence
  with a separate `MON_GET_DATABASE` query using the existing grant. The separate query lets the
  standard metrics and status check report if the resource query fails. Submit commits and rollbacks
  as rates, matching PostgreSQL. Use `monotonic_count` for the remaining measurements. Retain Db2's
  native units. Matching the type of the overflow counts and totals lets users calculate the fraction
  of sorts or joins that overflowed over the same interval.

  | Metric | Db2 element | Submission | Unit | Peer |
  | --- | --- | --- | --- | --- |
  | `ibm_db2.transaction.commits` | `total_app_commits` | `rate` | transaction | `postgresql.commits` |
  | `ibm_db2.transaction.rollbacks` | `total_app_rollbacks` | `rate` | transaction | `postgresql.rollbacks` |
  | `ibm_db2.sort.total` | `total_sorts` | `monotonic_count` | operation | |
  | `ibm_db2.sort.overflows` | `sort_overflows` | `monotonic_count` | operation | `mysql.performance.sort_merge_passes` |
  | `ibm_db2.hash_join.total` | `total_hash_joins` | `monotonic_count` | operation | |
  | `ibm_db2.hash_join.overflows` | `hash_join_overflows` | `monotonic_count` | operation | `mysql.performance.created_tmp_disk_tables` |
  | `ibm_db2.lock.escalations` | `lock_escals` | `monotonic_count` | event | |
  | `ibm_db2.cpu.time` | `total_cpu_time` | `monotonic_count` | microsecond | |
  | `ibm_db2.request.time` | `total_rqst_time` | `monotonic_count` | millisecond | |
  | `ibm_db2.wait.time` | `total_wait_time` | `monotonic_count` | millisecond | |
  | `ibm_db2.io.pool_read_time` | `pool_read_time` | `monotonic_count` | millisecond | `postgresql.blk_read_time` |
  | `ibm_db2.io.pool_write_time` | `pool_write_time` | `monotonic_count` | millisecond | `postgresql.blk_write_time` |
  | `ibm_db2.log.disk_wait_time` | `log_disk_wait_time` | `monotonic_count` | millisecond | |

- **`DB2M-2` Index metrics, on by default.** MySQL `index_metrics` and SQL Server
  `index_usage_metrics` are on by default. Db2 uses MySQL's `index_metrics` options and
  defaults. Collection runs with or without DBM. The defaults are a 300-second interval
  and a limit of 1,000 indexes per poll, ranked by estimated leaf-page bytes. The `collection_interval` option is
  hidden. With one set of instance tags, a full poll can emit up to 4,000 series across the four metrics.
  Each series carries `schema`, `table`, `index`, and `index_schema` tags.

  | Metric | Db2 source | Type | Peer |
  | --- | --- | --- | --- |
  | `ibm_db2.index.scans` | `MON_GET_INDEX.index_scans` | count | `mysql.index.reads`, `sqlserver.index.user_scans` |
  | `ibm_db2.index.only_scans` | `MON_GET_INDEX.index_only_scans` | count | |
  | `ibm_db2.index.key_updates` | `MON_GET_INDEX.key_updates` | count | `mysql.index.updates`, `sqlserver.index.user_updates` |
  | `ibm_db2.index.size` | see `DB2M-6` | gauge (byte) | `mysql.index.size` |

- **`DB2M-3` Table metrics, opt-in.** Every peer makes per-table metrics opt-in: Postgres
  `relations`, SQL Server `table_size_metrics`, ClickHouse `schema_metrics`. Db2 adds a
  `table_metrics` block with the same shape as `index_metrics`: `enabled` (default `false`),
  hidden `collection_interval` (default `300`), and `limit` (default `300`, Postgres
  `max_relations`). Order by schema and table name to keep the set stable as activity changes.
  The block follows the MySQL interval convention used by Db2 index metrics.
  The same settings apply with or without DBM. Series are tagged `schema` and `table`.
  Table and index scans are cumulative Db2 counters. Submit both as monotonic counts.

  | Metric | Db2 source | Type | Peer |
  | --- | --- | --- | --- |
  | `ibm_db2.table.rows_read` | `MON_GET_TABLE.rows_read` | count | |
  | `ibm_db2.table.rows_inserted` | `MON_GET_TABLE.rows_inserted` | rate | `postgresql.rows_inserted` |
  | `ibm_db2.table.rows_updated` | `MON_GET_TABLE.rows_updated` | rate | `postgresql.rows_updated` |
  | `ibm_db2.table.rows_deleted` | `MON_GET_TABLE.rows_deleted` | rate | `postgresql.rows_deleted` |
  | `ibm_db2.table.scans` | `MON_GET_TABLE.table_scans` | count | `postgresql.seq_scans` |
  | `ibm_db2.table.overflow_accesses` | `MON_GET_TABLE.overflow_accesses` | count | |
  | `ibm_db2.table.row_count` | see `DB2M-6` | gauge (row) | `sqlserver.table.row_count`, `clickhouse.table.rows` |
  | `ibm_db2.table.size` | see `DB2M-6` | gauge (byte) | `sqlserver.table.total_size`, `clickhouse.table.bytes` |

- **`DB2M-4` Collection.** Index and table metrics run on the normal Agent check connection
  when enabled and their collection interval elapses. Db2 reports activity
  for objects accessed since database activation. The check aggregates data partitions by
  object, excludes system schemas (`SYS%`, `NULLID`, `SQLJ`), and limits table metrics
  to user tables.
- **`DB2M-5` Privileges and errors.** Index usage needs `MON_GET_INDEX` and `SYSCAT.INDEXES`.
  Index size also uses `SYSCAT.DATAPARTITIONS` and the existing `MON_GET_TABLESPACE` grant.
  Table activity needs `MON_GET_TABLE`. Table size and estimated row count also use
  `MON_GET_TABLESPACE` and `SYSCAT.TABLES`. If index size collection fails, the usage
  fallback attempts to collect the most-scanned indexes up to the same limit. The check logs one
  warning for that poll. Table activity continues when table storage collection fails. Failed
  collections are eligible again at the next interval. A failed database resource query logs a
  warning and uses the existing connection on the next check. The README lists the grants.
- **`DB2M-6` Sizes and row counts.** Index size estimates leaf-page bytes from
  `MON_GET_INDEX.NLEAF` and the tablespace page size for the index. Table size estimates logical
  bytes for the storage objects and partitions reported by `MON_GET_TABLE`. Both gauges
  depend on objects appearing in the monitor since database activation. Table row count
  reflects the latest `SYSCAT.TABLES.CARD` estimate for a selected table and can lag writes.
  If bytes are unavailable for any returned partition, the check omits the size and can still
  emit the catalog row count when known. See the [candidate measurements](DESIGN.md#size-and-row-count-measurements).
- **`DB2M-7` Versions and topologies.** Db2 LUW 11.1, 11.5, and 12.1, single-member databases,
  matching the existing Preview scope. Counters are for the connected member, like existing
  metrics. In HADR deployments each monitored server reports its own counters.

## Deferred

1. Add physical buffer-pool writes, logger write time and I/O count, completed requests,
   lock wait count and time, and log disk wait count using existing monitor queries. These
   counters distinguish more work from slower operations.
2. Add HADR role, state, connection status, and log shipping and replay gaps as a separate
   milestone.

Other deferred work includes dashboard widgets and recommended monitors, unused-index detection
(`SYSCAT.INDEXES.LASTUSED`), memory pools, cache hit ratios, configuration, historical deadlocks,
pureScale and DPF aggregation, Db2 for z/OS, and Db2 for i.
