# IBM Db2 resource and object metrics

[Product decisions](SPEC.md)

## Collection

The check runs a separate `MON_GET_DATABASE(-1)` statement for the 13 resource counters
using the main check connection, tags, and cadence. `query_database` uses its original
projection, so it can still report standard metrics and status if the
resource statement fails. The check logs a warning and skips the immediate reconnect on a
resource statement error. `query_database_resources` submits commits and rollbacks as rates
and the other database metrics as monotonic counts. CPU time uses microseconds. Request, wait,
and I/O time use milliseconds. Commits and rollbacks count application activity. Sort and hash
join overflows measure sort heap exhaustion. Submit overflows and their totals as counts so
users can calculate overflow ratios over the same interval.
[Db2 monitor element reference](https://www.ibm.com/docs/en/db2/11.1.0?topic=reference-t) · [IBM overflow definitions](https://ibm.github.io/dmctop-wiki/Overview/db_overview/)

Index and table queries use the same connection. Each enabled query is
eligible on the first check and is gated thereafter by elapsed time since its last attempt.
The check's cadence determines when the next eligible run occurs. Each statement carries the
`DDIGNORE` comment used for check-owned SQL. The queries use member `-1` and aggregate data
partitions by object identity. The SQL excludes `SYS%`, `NULLID`, and `SQLJ` using the same
predicate as schema collection. The collector trims trailing padding from object labels and
adds the existing instance and database tags. Index and table scans are submitted as
monotonic counts. Row insert, update, and delete rates use the same submission type as PostgreSQL.

- Index usage joins `MON_GET_INDEX` to catalog index identities by table schema, table name,
  and index ID. An index belongs to both its own schema and its table's schema. The default
  query also resolves the page size of each index partition from `SYSCAT.DATAPARTITIONS`
  and `MON_GET_TABLESPACE`. Indexes with a complete size estimate rank first, then by
  estimated leaf bytes, scan count, index schema, and index name. When the statement fails,
  an index usage statement applies the same limit by scans on that run.
- Table activity filters `MON_GET_TABLE` to `USER_TABLE` and orders the grouped results by
  table schema and name before applying the limit. That gives a stable set when table activity
  changes. The separate storage statement applies the same filter, order, and limit. It
  sums base and column data pages with the data page size, index pages with the index page
  size, and long, LOB, and XML pages with the long data page size. IBM's dmctop uses the
  same logical-page approach for table utilization. `MON_GET_TABLE` reports accessed tables
  and returns `NULL` for index pages on range-partitioned tables. If the bytes for any returned
  partition cannot be computed, the check omits the table size. The query takes catalog cardinality
  once per table, so a known row count can still appear.
  [IBM table utilization](https://ibm.github.io/dmctop-wiki/Storage/table_utilization/) · [Db2 index page semantics](https://www.ibm.com/docs/en/db2/11.1.0?topic=reference-i)

An object collection failure logs its SQLCODE and SQLSTATE. For authorization errors the warning
includes the grants for the failed collection. When the index size query fails, the usage fallback
determines which warning is logged. If it succeeds, the check warns about missing size metrics.
If both queries fail, it warns once about the usage failure. Object queries skip the connection's
immediate retry and can run again on the next eligible check.

## Configuration

| Block | `enabled` | `collection_interval` | `limit` |
| --- | --- | --- | --- |
| `index_metrics` | `true` | `300` seconds, hidden | `1000` |
| `table_metrics` | `false` | `300` seconds, hidden | `300` |

The two blocks use the MySQL option shape and apply with or without DBM. The interval is a
number in seconds, truncated to a whole second as in MySQL. The minimum is one second. A
limit is a positive integer. Blank options receive the block defaults. The README lists the database privileges.

## Delivery

The first pull request adds database counters and index and table activity, ranking indexes by
scan count. The second adds object size and estimated table cardinality, and ranks indexes
by estimated size when the size query succeeds.
[Activity metrics #26468](https://github.com/DataDog/integrations-core/pull/26468) · [Storage metrics #26469](https://github.com/DataDog/integrations-core/pull/26469)

## Verification

The SQL experiments used a disposable Db2 11.1.4.4 database. The integration suites ran
in the repository's x86-64 test environments.

| Check | Outcome |
| --- | --- |
| Db2 11.1.4.4 columns and privileges | The database projection returned all 13 fields. Both object monitor functions expose the requested fields and the database had `MON_OBJ_METRICS=EXTENDED`. An accessed regular table reported `USER_TABLE` and a declared temporary table reported `TEMP_TABLE`. A separate account on a restrictive database received `SQLCODE=-551` / `SQLSTATE=42501` for each of `MON_GET_INDEX`, `MON_GET_TABLE`, and `SYSCAT.INDEXES`. |
| Timing units | IBM documents microseconds for `TOTAL_CPU_TIME` and milliseconds for the other timer columns. Unit conversions were checked against the monitor reference. |
| Db2 11.1 partition fixture | The cached Taskana 11.1 image returned `SQLCODE=-8027` for range partitioning because its license does not include that feature. |
| Local unit tests | `ddev --no-interactive test ibm_db2:py3.13-11.1,py3.13-11.5.5.1,py3.13-12.1.5.0 -- -m 'not integration and not e2e'` passed in all three environments. Each collected 189 passing tests, one skip, and 56 deselections. These ran without a Db2 server. |
| Local format, lint, and metadata | `ddev test -fs ibm_db2`, `ddev test --lint ibm_db2`, `ddev validate config -s ibm_db2`, `ddev validate models -s ibm_db2`, and `ddev validate metadata ibm_db2` passed. |

The follow-up unit run passed 190 tests in each standalone environment, including both
index authorization fallback outcomes. A synthetic partition check verified that the
size estimate is omitted when a returned partition's bytes are unavailable.

The regression test runs the standard check with table metrics enabled and verifies that an
unsupported resource column leaves the existing database metrics, status check, and object
queries available.

### Live test matrix

The activity and storage implementation passed all five live environments before the DBM gate
and separate database query were added. The storage guard and warning changes were verified
with unit tests and synthetic partition rows.

| Environment | Result |
| --- | --- |
| `py3.13-11.1` | 237 passed, 9 skipped |
| `py3.13-11.5.5.1` | 238 passed, 8 skipped |
| `py3.13-12.1.5.0` | 238 passed, 8 skipped |
| `py3.13-11.5.5.1-hadr` | 4 passed |
| `py3.13-12.1.5.0-hadr` | 4 passed |

The three standalone suites verified default index collection, opt-in table activity,
sizes, estimated row count, tags, and the 13 database metrics. Both HADR suites verified
that the primary and readable standby emit the new database counters.

### Agent smoke

The stock Datadog Agent 7.86.1 and the local integration package ran against
Db2 12.1.5.0 through `ddev env start --dev` and `ddev env agent ... check`.
The smoke enabled table collection and checked twice at one-second object intervals.
All 25 names added to metric metadata appeared in Agent output. Agent intake pointed to
loopback with a dummy key.

### Size and row-count measurements

The Db2 11.1.4.4 spike created and touched 2,000 tables with three indexes each. The
numbers are wall-clock SQL execution and result retrieval over loopback after warming
the statement. Each median and nearest-rank p95 uses 20 observations. The SQL probes
ran independently of the Python check.

| Candidate | Returned rows | Median (ms) | p95 (ms) |
| --- | ---: | ---: | ---: |
| Existing database projection | 1 | 0.578 | 0.740 |
| Expanded database projection | 1 | 0.811 | 0.840 |
| Unbounded index usage | 6,000 | 85.151 | 88.989 |
| Unbounded table activity | 2,000 | 26.017 | 29.662 |
| Index leaf bytes with catalog partition placement and limit | 1,000 | 48.118 | 48.983 |
| Table logical bytes with catalog cardinality and limit | 300 | 13.450 | 15.796 |
| Cardinality alone | 2,000 | 10.079 | 11.271 |
| Physical table sizes restricted to 300 tables | 300 | 11,134.481 | 13,498.187 |
| Physical size of one table | 1 | 1.193 | 1.318 |
| Physical index information for one table | 3 | 0.542 | 0.587 |

A single unbounded `ADMIN_GET_INDEX_INFO` run returned 6,000 rows in 45.577 seconds.
A concurrent unbounded `ADMIN_GET_TAB_INFO` run returned 2,000 rows in 51.864 seconds.
These are single observations.

The sample table reported 45,056 logical bytes and 524,288 physically allocated bytes.
The administrative index function gave each of the three indexes the same 262,144-byte
allocation of the shared index object. The monitor reported 4,096 leaf-page bytes per
index. Ranking by leaf bytes selects per-index estimates and avoids attributing the
shared allocation to each index. The bounded physical table-size call took close to a
full 15-second check interval at p95, so the table gauge uses the faster logical
estimate. Tablespace metrics remain the capacity signal for allocated storage.
IBM documents the administrative size meanings and the tablespace placement rules.
[Administrative index information](https://www.ibm.com/docs/en/db2/11.5.x?topic=aracp-admin-get-index-info-table-function-return-index-information)
[Administrative table information](https://www.ibm.com/docs/en/db2/11.1.0?topic=aracp-admin-get-tab-info-retrieve-table-size-state-information)
[Data, index and long data placement](https://www.ibm.com/docs/en/db2/12.1.x?topic=tables-placement-partitions)

After RUNSTATS recorded eight rows, inserting two more left `CARD=8` with ten rows present.
A second table with no statistics reported `CARD=-1`. The check uses the available
RUNSTATS estimate and suppresses the unknown sentinel. Exact on-demand counts would need
to read table or index data, so this path does no per-table count queries.

### Timed check runs and grants

The restarted 11.1.4.4 fixture was explicitly activated before the warmup, then
touched all 2,000 tables and 6,000 indexes. Each mode ran `AgentCheck.run()` in a
Python process with the Agent aggregator stub, a warm check connection,
and loopback database access. Each reported median and nearest-rank p95 uses 20
samples after one warmup. The one-second object interval made the statements due
on every measured run. The wait between runs is outside the measurement.

| Check mode | Median (ms) | p95 (ms) |
| --- | ---: | ---: |
| Base revision `e0d4f7259754` | 3.541 | 3.649 |
| New revision with default index metrics | 83.155 | 85.726 |
| New revision with index and table metrics | 121.836 | 127.118 |

The live restrictive-user check confirmed that the original grants retain database
metrics when all object grants are missing. With just the object usage grants,
index and table activity continued while the storage metrics were absent.

### Partitioned objects

A Db2 12.1.5.0 probe created a two-partition table with one partitioned and one
nonpartitioned index. Db2 reported two and one inserted rows across the table
partitions and one leaf page in each partition of the partitioned index. The check
emitted one table activity total, one table row count of three, and one size
per object. The partitioned index size matched the sum of both leaf pages times
the table-space page size. The nonpartitioned index also emitted a size.
