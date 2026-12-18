# IBM Db2 resource and object metrics: SPEC

**Maturity:** Database Monitoring for Db2 Preview.
**Design:** [DESIGN.md](DESIGN.md).

## Purpose and scope

Fill the metric gaps between the Db2 check and the Postgres, MySQL, SQL Server, and ClickHouse
integrations. Match their defaults, option shape, and collection behavior where Db2 exposes
equivalent data. The scope is the Agent integration.

## Decisions

Each decision names the peer behavior it copies.

- **`DB2M-1` Database counters, always on.** Postgres collects commits, rollbacks, and block
  I/O time on every check run with no option. Db2 does the same by adding these columns to the
  check's existing `MON_GET_DATABASE` query. No option, no new grant. Submit the Postgres
  transaction and MySQL overflow equivalents as rates. Use `monotonic_count` for I/O times and the remaining
  cumulative measurements. Retain Db2's native units:

  | Metric | Db2 element | Submission | Unit | Peer |
  | --- | --- | --- | --- | --- |
  | `ibm_db2.transaction.commits` | `total_app_commits` | `rate` | transaction | `postgresql.commits` |
  | `ibm_db2.transaction.rollbacks` | `total_app_rollbacks` | `rate` | transaction | `postgresql.rollbacks` |
  | `ibm_db2.sort.total` | `total_sorts` | `monotonic_count` | operation | |
  | `ibm_db2.sort.overflows` | `sort_overflows` | `rate` | operation | `mysql.performance.sort_merge_passes` |
  | `ibm_db2.hash_join.total` | `total_hash_joins` | `monotonic_count` | operation | |
  | `ibm_db2.hash_join.overflows` | `hash_join_overflows` | `rate` | operation | `mysql.performance.created_tmp_disk_tables` |
  | `ibm_db2.lock.escalations` | `lock_escals` | `monotonic_count` | event | |
  | `ibm_db2.cpu.time` | `total_cpu_time` | `monotonic_count` | microsecond | |
  | `ibm_db2.request.time` | `total_rqst_time` | `monotonic_count` | millisecond | |
  | `ibm_db2.wait.time` | `total_wait_time` | `monotonic_count` | millisecond | |
  | `ibm_db2.io.pool_read_time` | `pool_read_time` | `monotonic_count` | millisecond | `postgresql.blk_read_time` |
  | `ibm_db2.io.pool_write_time` | `pool_write_time` | `monotonic_count` | millisecond | `postgresql.blk_write_time` |
  | `ibm_db2.log.disk_wait_time` | `log_disk_wait_time` | `monotonic_count` | millisecond | |

- **`DB2M-2` Index metrics, on by default.** MySQL `index_metrics` and SQL Server
  `index_usage_metrics` are on by default. Db2 adds an `index_metrics` block with MySQL's exact
  options: `enabled` (default `true`), hidden `collection_interval` (default `300`), and `limit`
  (default `1000`, the largest indexes by estimated leaf-page bytes). Series are
  tagged `schema`, `table`, `index`, and `index_schema`.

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
  Series are tagged `schema` and `table`.

  | Metric | Db2 source | Type | Peer |
  | --- | --- | --- | --- |
  | `ibm_db2.table.rows_read` | `MON_GET_TABLE.rows_read` | count | |
  | `ibm_db2.table.rows_inserted` | `MON_GET_TABLE.rows_inserted` | rate | `postgresql.rows_inserted` |
  | `ibm_db2.table.rows_updated` | `MON_GET_TABLE.rows_updated` | rate | `postgresql.rows_updated` |
  | `ibm_db2.table.rows_deleted` | `MON_GET_TABLE.rows_deleted` | rate | `postgresql.rows_deleted` |
  | `ibm_db2.table.scans` | `MON_GET_TABLE.table_scans` | rate | `postgresql.seq_scans` |
  | `ibm_db2.table.overflow_accesses` | `MON_GET_TABLE.overflow_accesses` | count | |
  | `ibm_db2.table.row_count` | see `DB2M-6` | gauge (row) | `sqlserver.table.row_count`, `clickhouse.table.rows` |
  | `ibm_db2.table.size` | see `DB2M-6` | gauge (byte) | `sqlserver.table.total_size`, `clickhouse.table.bytes` |

- **`DB2M-4` Collection.** Index and table metrics run inside the normal check run, gated by
  `collection_interval`, like MySQL index metrics and SQL Server database metrics. Partitioned
  objects are summed across partitions. System schemas (`SYS%`, `NULLID`, `SQLJ`) and temporary
  tables are excluded, as in Db2 schema collection. Counters come from Db2 and cover objects
  accessed since database activation. The selected size sources have the same coverage.
- **`DB2M-5` Privileges and errors.** Index usage needs `MON_GET_INDEX` and `SYSCAT.INDEXES`.
  Index size also uses `SYSCAT.DATAPARTITIONS` and the existing `MON_GET_TABLESPACE` grant.
  Table activity needs `MON_GET_TABLE`. Table size and estimated row count also use
  `MON_GET_TABLESPACE` and `SYSCAT.TABLES`. A privilege error logs the grants for the statement
  and collection retries at the next interval. When the index size statement fails, the usage
  query can still collect the most-scanned indexes. Table activity has its own query and
  continues when the storage query fails. The README lists the grants.
- **`DB2M-6` Sizes and row counts.** Estimate index size from `MON_GET_INDEX.NLEAF` and
  the index table space page size. This measures per-index leaf pages. Estimate table size
  from the logical page counts and their respective table space page sizes in `MON_GET_TABLE`.
  This covers the storage objects that the table function reports. Row count is the
  `SYSCAT.TABLES.CARD` statistic and is omitted when Db2 has no value. See the
  [candidate measurements](DESIGN.md#size-and-row-count-measurements).
- **`DB2M-7` Versions and topologies.** Db2 LUW 11.1, 11.5, and 12.1, single-member databases,
  matching the existing Preview scope. Counters are for the connected member, like existing
  metrics. In HADR deployments each monitored server reports its own counters.

## Deferred

- Dashboard widgets and recommended monitors for the new metrics.
- Unused-index detection for indexes never accessed since activation (`SYSCAT.INDEXES.LASTUSED`).
- Memory pools, cache hit ratios, HADR, configuration, and historical deadlocks.
- pureScale and DPF aggregation, Db2 for z/OS, and Db2 for i.
