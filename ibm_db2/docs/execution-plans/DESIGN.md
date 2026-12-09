# IBM Db2 execution plans: DESIGN

**Status:** the four implementation slices are committed on `jmp/db2-execution-plans`.
[Agent verification](#agent-verification) records the checks and evidence.
**Spec:** [SPEC.md](SPEC.md). Decision IDs (`DB2P-n`) refer to it.

## Summary

The `ibm_db2` check gains one helper, `ExecutionPlanCollector`, in a new module
`datadog_checks/ibm_db2/execution_plans.py`. The existing query metrics job owns and drives it.

1. The query metrics job (`QueryMetricsCollector`, job name `query-metrics`) reads the package
   cache, diffs counters, resolves obfuscated text, and submits its metrics payload, as today.
   Its counters query also reads `PLANID`.
2. The job then hands the changed sections to the collector. The collector groups them by query
   signature and `PLANID`, skips pairs it sent in the last 15 minutes, and orders the rest by
   elapsed time in the interval.
3. For each pair, the collector calls `SYSPROC.EXPLAIN_FROM_SECTION` for one representative
   section, on its own connection with autocommit off. It reads the explain tables for that one
   explain request, then rolls back. No explain rows remain. It stops at the collection deadline.
4. The collector builds a JSON plan definition from allowlisted columns and argument types. It
   obfuscates each predicate with the check's existing SQL obfuscation.
5. If the running Agent's plan obfuscator knows Db2's plan fields, the collector also passes the
   definition through it. A one-time probe decides this.
6. The collector submits one `dbm_type: "plan"` event per plan through
   `database_monitoring_query_sample` (track `dbm-samples`). The plan signature is the hex form
   of `PLANID`.

```text
query-metrics job thread
  MON_GET_PKG_CACHE_STMT ──► QueryStats.diff ──► resolve_obfuscations ──► dbm-metrics payload (unchanged)
                                   │ changed rows (+ PLANID)
                                   ▼
                     ExecutionPlanCollector  (plan connection, autocommit off)
                       CALL EXPLAIN_FROM_SECTION(executable_id, 'M', NULL, member, schema, ...)
                       SELECT EXPLAIN_INSTANCE / _STATEMENT / _OPERATOR / _STREAM / _ARGUMENT / _PREDICATE / _OBJECT
                       ROLLBACK
                       build definition, obfuscate predicates
                       [Agent knows Db2 keys?] ──► obfuscate_sql_exec_plan
                       ──► dbm-samples event (dbm_type: plan)
```

**Model.** The closest existing design is the SQL Server plan-cache path
(`sqlserver/datadog_checks/sqlserver/statements.py`, `_collect_plans`, `_load_plan`, and
`build_plan_events`). This design matches it wherever Db2 allows:

- The statement metrics job collects plans from the rows it already read, after it submits
  metrics.
- It reads the cached plan by a server identifier (`plan_handle`) instead of re-explaining text.
- It uses the server's plan hash (`query_plan_hash`) as `db.plan.signature`.
- It rate-limits per query signature and plan hash (4 per hour), and stops at a deadline of one
  collection interval.
- Its event envelope, engine block, and debug metric names are the ones this design reuses.

Oracle, in the Agent's Go code (`pkg/collector/corechecks/oracle/statements.go`), follows the
same pattern with `v$sql_plan_statistics_all` and `plan_hash_value`. Its definition uses the
plan view's column names, as Db2's uses the explain table column names. Its configuration block
is `execution_plans.enabled`, the name this design reuses. Postgres, MySQL, ClickHouse, and
MongoDB re-explain sampled query text, which does not fit Db2's package cache. Postgres and
MySQL are the precedent for passing plans through the Agent plan obfuscator.

**What stays the same.** Query metrics, full query text (FQT), activity snapshots, their
connections, and their payloads do not change, except for one extra column in the counters query.
This milestone changes nothing in `datadog_checks_base`, the Agent, the backend, or the UI, and
adds no DBM health events.

**Consequential choices.**

- Section explain reports the plan Db2 actually used and needs no privileges on application
  tables. In exchange, a DBA must create explain tables, and Db2 fills only `TOTAL_COST` and
  `FIRST_ROW_COST` among the cost columns.
- Collecting plans inside the metrics job reuses its package cache read and obfuscation results.
  In exchange, plan work lengthens that job's run, up to one collection interval.
- The check obfuscates plans itself on every Agent, so the Agent obfuscator update is
  non-blocking (`DB2P-18`).

**Material limitation.** Nobody can see these plans in the DBM UI until later milestones. This
milestone is verified at the Agent, on the wire, and on the `databasequery` track.

## Agent verification

Workspace evidence is under `/home/bits/db2-execution-plans-20261209T035407Z/` on
`workspace-db2-query-metrics`. Paths below are relative to that directory unless specified.
The tracked integration started at `045a9fd5e9`. Runtime checks use integrations-core
`e13be4f7e2` unless otherwise noted.

### Completed: predicate obfuscation with go-sqllexer (local, synthetic)

- **Claim:** the SQL obfuscation that the check already uses removes literals and comments from
  Db2 predicate text (`DB2P-9`).
- **How:** a Go program (`/tmp/db2-pred-obf/main.go`, not committed) ran 23 predicate shapes
  through `sqllexer.ObfuscateAndNormalize` from go-sqllexer `v0.2.7`, the version the Agent pins
  (`pkg/obfuscate/go.mod`). It used `dbms: ibm_db2` and the Agent's default replacement options,
  as `ObfuscateWithSQLLexer` (`pkg/obfuscate/sql.go`) sets them.
- **Result:** no literal or comment survived in any case. Covered shapes: string, numeric,
  timestamp, `X''`, `BX''`, `G''`, and `UX''` literals; doubled quotes; backslashes; `IN`
  lists; `BETWEEN`; `LIKE`; trailing reoptimization comments; an unterminated literal; and
  Db2 internal names such as `Q1.$C0` and `Q1.$RID$`.
- **Quirks (cosmetic, no leak):**
  - `IS NOT NULL` becomes `IS NOT ?`.
  - `$INTERNAL_FUNC$()` is read as a dollar-quoted string, so `(Q1.C1 = $INTERNAL_FUNC$())`
    becomes `( Q1.C1 = ?`.
- **Not established:** that real `PREDICATE_TEXT` uses only these shapes, or that the Python
  path passes the same options. The canary tests and the wire scan cover both.

### Completed: Agent plan obfuscator with and without Db2 keys (local, synthetic)

- **Claim:** the obfuscator update can be non-blocking (`DB2P-18`). An Agent without Db2 keys must
  be detectable, and an Agent with them must keep the format and values the check produces.
- **How:** a Go program (`/tmp/db2-plan-obf/`, not committed) called
  `Obfuscator.ObfuscateSQLExecPlan` from the local datadog-agent `pkg/obfuscate` (`5712a49a`). It
  used the default key lists copied from `pkg/collector/python/datadog_agent.go`:
  14 `ObfuscateSQLValues` keys and 134 `KeepValues` keys. Input was a Db2 definition in the
  [proposed format](#plan-event-contract).
- **Results:**
  - With today's lists, every Db2 value became `"?"`, and the probe reported "unsupported".
  - None of the 20 proposed Db2 keys, nor `predicate_text`, matches an existing key.
  - With the Db2 keys added, every value was kept and `predicate_text` was SQL-obfuscated. A
    predicate the check had already obfuscated came out unchanged. The probe reported
    "supported".
  - `"predicate_text": null` became the error string
    `Datadog-agent failed to obfuscate SQL string...`. The check therefore omits the key instead
    of sending `null`.
  - The Agent pass also turns `IS NOT NULL` into `IS NOT ?`, so both paths produce the same text.
- **Not established:** the Python binding (`datadog_agent.obfuscate_sql_exec_plan`) and customer
  overrides of `apm_config.obfuscation.sql_exec_plan`. The unit tests cover the probe logic; the
  wire run covers the binding on a real Agent.

### Environment

- **Host:** the workspace `db2-query-metrics` (`aws:m5d.4xlarge`, x86_64, `us-east-1`).
  The Db2 handoffs place the tested Agent images, the demo lab, and the November 19 query
  activity staging run (`/home/bits/db2-activity-staging-20261119T192430Z/`) there.
  `db2-query-samples` (same instance type, created November 17) is the fallback.
  - The IBM Db2 images have no arm64 build, so Apple Silicon results are not trustworthy.
  - `ssh workspace-db2-query-metrics` resumes the workspace automatically.
  - On resume, check the Docker state first. Use distinct container names and ports, and leave
    the retained labs and the staging Agent `db2-main-staging-20261026` unchanged.
- **Db2 versions:** the check's test matrix, `11.1`, `11.5.5.1`, and `12.1.5.0` (`ibm_db2/hatch.toml`).
- **Driver:** `ibm_db` 3.2.6.
- **Revisions:** record the integrations-core and datadog-agent commits under test for each run.

### Inherited verification

- Query metrics, FQT, restricted-user grants, and HADR were verified for Agent `7.86.0-rc.2`
  (`~/Desktop/DB2/DB2-RC2-Validation-20261030/RESULTS.txt`).
- The wire format of every DBM track was captured from a real Agent
  (`~/Desktop/DB2/DB2-Capture-20261102/PROFILE.md`). No plan events existed then.
- Query activity was verified on staging (`/home/bits/db2-activity-staging-20261119T192430Z/RESULTS.txt`
  on `db2-query-metrics`, reported in `~/Desktop/DB2/Db2-Query-Activity-Hijinx-Handoff.md`).

### Completed assumption spikes

The scratch runs used ibm_db 3.2.6 and isolated containers with Db2 11.1.4.4,
11.5.5.1, and 12.1.5.0 at the workspace base `045a9fd5e9`. They did not run an Agent.

- `callproc` returned the requester, timestamp as a Python `datetime`, source name, source
  schema, source version, and resolved explain schema on all three versions. The returned key
  selected the inserted rows. Each schema had 17 tables from `SYSINSTALLOBJECTS`, all empty
  after rollback. See `spike-111.log`, `spike-115.log`, and `spike-121.log`.
- The seven reader tables and their column types were checked with `DESCRIBE TABLE`.
  See `describe-111.log`, `describe-115.log`, and `describe-121.log`.
- The two literal variants had plan ID `1614689597520409310` on each version. After
  `CREATE INDEX`, `RUNSTATS`, and a cache flush, the section changed from
  `RETURN → TBSCAN` to `RETURN → FETCH → IXSCAN` and the plan ID changed to
  `5956107504806508540`. See the three spike logs.
- The restricted user could explain a fresh section with `CONNECT`, `EXECUTE` on the
  procedure, and `INSERT, SELECT` on the explain tables. Application-table `SELECT` failed
  with SQLCODE `-551`. The first restricted attempt used the section ID captured before the
  grants and returned `-20501`. Executing the query again after granting permissions resolved
  it without extra grants. See `spike-*.log` and `permission-*.log`.
- The read-enabled HADR 12.1.5.0 standby returned SQLCODE `-1773` on an
  otherwise valid section. See `hadr-spike.log`. Both supported HADR versions were
  also checked through the final integration suite.
- Absent explain tables returned SQLCODE `-219` across the matrix. The final
  reader probe confirmed SQLCODE `-551` without procedure authorization, working fallback to
  `SYSTOOLS`, autocommit off, and a CLI query timeout of 10 seconds on each version.
  See `latency-*.log` and `reader-evidence-*.log`.
- A 12.1.5.0 process exited with an open explain transaction. Db2 rolled it back, leaving all
  17 tables empty and preserving the explained section ID, plan ID, and execution counter.
  The cataloged DSN path also connected with autocommit off and the configured timeout.
  See `disconnect-check.log` and `cataloged-dsn.log`.

Call and rollback times in milliseconds, measured across 50 attempts for each statement shape.
The p95 uses the nearest rank. The samples exclude the seven reads, serialization, and submission.
See `latency-111.log`, `latency-115.log`, and `latency-121.log`.

| Db2 version | Point lookup p50 | Point lookup p95 | Three-table join p50 | Three-table join p95 |
| --- | ---: | ---: | ---: | ---: |
| 11.1.4.4 | 12.835 | 14.291 | 13.827 | 15.517 |
| 11.5.5.1 | 12.344 | 13.606 | 13.805 | 16.493 |
| 12.1.5.0 | 12.235 | 13.134 | 15.068 | 17.553 |

Full reader times in milliseconds on `e13be4f7e2` include the procedure, seven reads, rollback,
and building the definition with the Python stub. There were 50 attempts per statement shape.
See `reader-evidence-*.log`.

| Db2 version | Point lookup p50 | Point lookup p95 | Three-table join p50 | Three-table join p95 |
| --- | ---: | ---: | ---: | ---: |
| 11.1.4.4 | 16.817 | 18.814 | 18.247 | 20.621 |
| 11.5.5.1 | 16.314 | 18.011 | 18.434 | 20.962 |
| 12.1.5.0 | 16.409 | 17.477 | 20.422 | 23.375 |

### Completed unit and integration suites

The local unit run passed 123 tests at `15942a2df8`. Formatting, lint, and generated
configuration and model validation passed through `ddev`. See `local-final-unit.log`
and `local-final-format.log`.

| Test environment | Result | Workspace evidence |
| --- | --- | --- |
| 11.1 | 141 passed, 6 skipped | `final-matrix-11.1.log` |
| 11.5.5.1 | 141 passed, 6 skipped | `final-matrix-11.5.5.1.log` |
| 12.1.5.0 | 141 passed, 6 skipped | `final-matrix-12.1.5.0.log` |
| 11.5.5.1 HADR | 2 passed | `matrix-11.5.5.1-hadr.log` |
| 12.1.5.0 HADR | 2 passed | `matrix-12.1.5.0-hadr.log` |

The regular suites were rerun at `15942a2df8` after adding the captured fixture.
The HADR suites ran at `e13be4f7e2`; the fixture change only affects the regular suites.

- Unit cases exercise the operator graph and output fields, the argument allowlist, omitted
  predicate text, Agent obfuscation with and without Db2 support, rate limiting, the deadline,
  setup retries, the event envelope, and the encoded size limit. The index lookup fixture
  contains the Db2 11.5.5.1 explain rows in `explain-rows-11.5.5.1.json`, with synthetic
  predicate and disallowed argument text added in the test.
- Integration cases exercise cached table scans, index scans, joins, `PLANID` changes,
  rollback on success and after a failed read, section eviction, collecting through the
  restricted account, and keeping metrics available when setup fails.
- The HADR case exercises the live standby through the check. It verifies one standby warning,
  continued query metrics, and zero plan events.

### Recorder and formatter verification

The recorder used the November 2 tooling on an internal Docker network with local intake.
The orders inventory workload ran from DataDog/dbm `70d4b87a` via
`make up/db2-app V=11.5` in an isolated Compose project. It used Db2 11.5.6.0.
The Agent binary was `65e49d988` (7.86.0-devel) with the integrations-core `e13be4f7e2`
Db2 package overlaid. See `wire-image.txt`, `wire-network.txt`, and `workload-start.log`.

The independent `db2exfmt` comparison passed for the literal and REOPT ONCE sections.
The instance owner committed the same executable IDs to two scratch schemas for formatting.
The formatted operator IDs, operator types, cumulative costs, and estimated rows matched the
captured plan events for both monitoring users within the formatter's output precision.
See `db2exfmt-comparison.json`.

Separate five-minute timing runs used the same Agent and workload with query activity
disabled. The table shows individual Agent timing samples in milliseconds, with p95
calculated by nearest rank. Those recorders scanned 233 nonempty bodies and found zero
canary hits or decode errors. See `timing-owner-ms.txt`, `timing-disabled-ms.txt`, and
`timing-recorder-scan.json`.

| Operation | Samples | p50 | p95 |
| --- | ---: | ---: | ---: |
| Query metrics job with plans off | 32 | 6.256 | 21.768 |
| Query metrics job with plans on | 31 | 6.400 | 87.691 |
| Plan load with plans on | 15 | 13.981 | 60.761 |

The 60-minute capture ran from 04:07:30 to 05:07:30 UTC on December 9, 2026.
Both monitoring users' raw Db2 predicates contained the REOPT parameter canary.
The recorder scanned the synthetic inventory SKUs, a dedicated literal, and the REOPT
parameter value in every request body, including warm-up and shutdown traffic.
The saved facts contain counters and plan identities. See `wire-final.json`,
`wire-final-checks.json`, and `wire-canary-reopt.log`.

| Monitoring mode | Plans in hour | Plans matching metrics | Plans whose section was sampled in activity | Requests scanned | Nonempty bodies scanned | Canary or SKU hits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Instance owner | 80 | 80 | 23 | 2,028 | 2,025 | 0 |
| Restricted | 80 | 80 | 23 | 2,032 | 2,029 | 0 |
| Plans disabled | 0 | 0 | 0 | 2,016 | 2,013 | 0 |

All overlapping activity samples agreed with the plan event's native plan ID. Every plan
signature matched the lowercase hex form of the native plan ID. The final checks recorded zero duplicate or
missing recorder sequence numbers, decode errors, and plan pairs repeated within 15 minutes.
The disabled Agent continued to send metrics and activity.


### Not verified by this plan

- pureScale, DPF, and Db2 for z/OS or i (out of scope, `DB2P-15`).
- Plan quality on very large customer workloads. The workspace workload is small.

## Baseline before execution plan collection

**The check.** `IbmDb2Check` (`ibm_db2.py`) extends `DatabaseCheck`. With `dbm: true` it registers
two `DBMAsyncJob`s through `register_async_job`. Each job owns its own `Db2Connection`:

- `QueryMetricsCollector` (`query_metrics.py`, job `query-metrics`, every 10 seconds). It reads
  `MON_GET_PKG_CACHE_STMT(NULL, NULL, NULL, -1)` keyed by `(MEMBER, EXECUTABLE_ID, INSERT_TIMESTAMP)`.
  It diffs counters with the base `QueryStats`. It fetches and obfuscates text only for changed
  keys, with `resolve_obfuscations` and `ObfuscationLookup`. It submits `ibm_db2_rows` to
  `dbm-metrics` and FQT (`dbm_type: "fqt"`) to `dbm-samples`.
- `QuerySamplesCollector` (`query_samples.py`, job `query-activity`, opt-in). It reads
  `MON_GET_ACTIVITY` and submits `ibm_db2_activity` to `dbm-activity`. Each activity row already
  carries `executable_id` (hex) and `planid` (integer).

`QueryStats.diff` copies non-counter columns into each changed row
(`datadog_checks_base/.../utils/db/query_metrics/stats.py`). A `PLANID` column added to the
counters query therefore reaches the collector without other changes.

**SQL obfuscation.** The check obfuscates SQL with `obfuscate_statement(text, OBFUSCATION_OPTIONS)`
(`utils.py`: `dbms: ibm_db2`, `obfuscate_and_normalize`). The Agent passes these options to
go-sqllexer, which treats backslashes in Db2 string literals as ordinary characters.

**Agent plan obfuscator.** `datadog_agent.obfuscate_sql_exec_plan(plan, normalize=False)` walks a
JSON plan (`pkg/obfuscate/json.go`):

- It keeps the value, and the whole subtree, under any key in `KeepValues`.
- It SQL-obfuscates the scalar value under any key in `ObfuscateSQLValues`.
- It replaces every other scalar with `"?"`. Keys match exactly, at any depth.
- The default lists (`defaultSQLPlanNormalizeSettings` and `defaultSQLPlanObfuscateSettings` in
  `pkg/collector/python/datadog_agent.go`) name only MySQL and Postgres keys.
- A customer can replace them with `apm_config.obfuscation.sql_exec_plan`.
- Its SQL pass uses the Agent-wide SQL settings, not the per-call `dbms: ibm_db2` options.

**Db2 explain facilities.**

- `EXPLAIN_FROM_SECTION(executable_id, 'M', NULL, member, explain_schema, ...)` explains a
  section that is in the package cache. It writes to the explain tables and returns the
  five-part key of the explain request as OUT parameters. It does not commit.
- Authorization is `EXECUTE` on the routine (or `EXPLAIN`, `SQLADM`, `DBADM`, `DATAACCESS`),
  plus `INSERT` on the explain tables.
- Errors: SQL20501 (section not found), SQL0219N (explain tables not found), SQL0551N
  (privilege).
- In section explain output (`EXPLAIN_LEVEL = 'S'`):
  - Only `TOTAL_COST` and `FIRST_ROW_COST` are filled among the cost columns.
  - `EXPLAIN_STREAM.PREDICATE_ID` is always -1.
  - `COLUMN_NAMES` is filled only for streams from base tables.
  - Many index statistics in `EXPLAIN_OBJECT` are -1.
- `EXPLAIN_PREDICATE.PREDICATE_TEXT` can end with a comment that holds a compile-time
  parameter value when the user has `DBADM` or `DB2_VIEW_REOPT_VALUES=YES`.
- `EXPLAIN_ARGUMENT` can hold remote query text (`RMTQTXT`, `RSUFFIX`), `XPATH` expressions,
  and environment variables (`ENVVAR`).
- Columns such as `OBJECT_TENANTID` exist only in 12.1. The reads use only columns present in
  11.1.

Sources: IBM Db2 12.1 documentation for
[EXPLAIN_FROM_SECTION](https://www.ibm.com/docs/en/db2/12.1.x?topic=er-explain-from-section-procedure-explain-statement-using-package-cache-package-cache-event-monitor-information),
[section explain differences](https://www.ibm.com/docs/en/db2/12.1.x?topic=information-differences-between-section-explain-explain-statement-output),
and the explain table references
([`EXPLAIN_OPERATOR`](https://www.ibm.com/docs/en/db2/12.1.x?topic=tables-explain-operator),
[`EXPLAIN_STREAM`](https://www.ibm.com/docs/en/db2/12.1.x?topic=tables-explain-stream),
[`EXPLAIN_PREDICATE`](https://www.ibm.com/docs/en/db2/12.1.x?topic=tables-explain-predicate),
[`EXPLAIN_ARGUMENT`](https://www.ibm.com/docs/en/db2/12.1.0?topic=tables-explain-argument),
[`EXPLAIN_OBJECT`](https://www.ibm.com/docs/en/db2/12.1.x?topic=tables-explain-object),
[`EXPLAIN_INSTANCE`](https://www.ibm.com/docs/en/db2/12.1.x?topic=tables-explain-instance)).

### Backend and UI today

This milestone changes neither. The facts below explain what happens to the events and why the
optional staging readback works. They were read from `dd-go` `origin/prod` `17ab457e14e5`,
`dd-source` `origin/main` `62e6d19907f3`, and `web-ui` `origin/preprod` `412d595ce2cf`
(2026-12-08).

- `dbm-events-processor` (`dd-go`) drops events whose `ddsource` the org does not support.
  `ibm_db2` is gated by `dbm_include_beta_dbms_ibm_db2`.
- `processPlanEvent` has no `ibm_db2` case, so a Db2 plan event gets the generic
  `processBaseEvent` and is written to the `databasequery` track.
- Only typed fields survive. `db.plan.definition` is raw JSON, so the object is kept.
  `QueryEvent` has no `ibm_db2` field, so the `ibm_db2` block is dropped.
- The UI hides plans for Db2 (`dbTypeSupportsExplainPlans(IBM_DB2)` is `false`) and has no Db2
  plan parser.

## Worked example

Hypothetical. The statement is modeled on the orders inventory workload's lookup
(`SELECT quantity FROM inventory_items WHERE sku = ? FOR UPDATE ...`), simplified to
`SELECT quantity FROM inventory_items WHERE sku = ?`. It assumes an index on `sku` and a
single-member database `ORDERS`.

1. **t = 0 s, query metrics job.** The counters query returns the section's row with `MEMBER = 0`,
   `EXECUTABLE_ID = 0100…0298` (hex), and `PLANID = 6117420382120914521`. `QueryStats.diff` has
   no baseline for the key, so no plan work happens.
2. **t = 10 s, query metrics job.** The execution count rose by 25 and elapsed time by 50 ms.
   `resolve_obfuscations` gives `query_signature = 3f7ba038a7ed5df1`. The job submits its
   metrics payload, then calls `ExecutionPlanCollector.collect(rows, deadline)` with the deadline
   10 seconds after the job's start.
3. **Candidate selection.** The pair (`3f7ba038a7ed5df1`, `54e5716d120d2e59`) is not in the
   15-minute limiter. Its representative section is the row above.
4. **Explain.** On the plan connection (autocommit off):
   `CALL SYSPROC.EXPLAIN_FROM_SECTION(x'0100…0298', 'M', NULL, 0, 'DATADOG', ?, ?, ?, ?, ?)`
   returns `explain_requester = DATADOG`, an `explain_time`, `source_name = SYSSH200`,
   `source_schema = NULLID`, and `source_version = ''`.
5. **Read.** Seven `SELECT`s use the five-part key. The statement and its dependent reads use
   `EXPLAIN_LEVEL = 'S'`, and the dependent reads also match the statement and section numbers.
   The reads return:
   - Operators: `RETURN(1)`, `FETCH(2)`, `IXSCAN(3)`.
   - Streams: `IXSCAN ← index APP.INVENTORY_ITEMS_SKU_IX`, `FETCH ← IXSCAN`,
     `FETCH ← table APP.INVENTORY_ITEMS`, `RETURN ← FETCH`.
   - Two predicates on `IXSCAN`: `START` and `STOP` on `(Q1.SKU = ?)`.
6. **Rollback.** `ROLLBACK` removes the rows inserted in step 4.
7. **Build.** `build_plan_definition` builds the definition below. It obfuscates each predicate
   with `obfuscate_statement` and keeps only the obfuscated text.
8. **Agent pass.** The probe ran once when the collector was created. On an Agent without Db2
   keys it reported "unsupported", so the definition is sent as built. On an Agent with them, the
   definition first goes through `obfuscate_sql_exec_plan`, with the same result.
9. **Submit.** The collector submits the event and records the pair in the limiter. The next
   explain of this pair is possible at t ≈ 15 min.

## Plan event contract

The envelope matches SQL Server's `build_plan_events`, with Db2's version field and engine block.

```json
{
  "host": "db2-a.example.com",
  "database_instance": "db2-a.example.com:50000",
  "ddagentversion": "7.88.0",
  "ddsource": "ibm_db2",
  "ddtags": "env:prod,database_hostname:db2-a.example.com,database_instance:db2-a.example.com:50000,db:orders",
  "timestamp": 1796745600123.4,
  "dbm_type": "plan",
  "cloud_metadata": {},
  "ibm_db2_version": "12.01.0500",
  "service": "orders-db",
  "db": {
    "instance": "orders",
    "plan": {
      "definition": {
        "explain_level": "S",
        "queryopt": 5,
        "isolation": "CS",
        "total_cost": 13.62,
        "operators": [
          {"operator_id": 1, "operator_type": "RETURN", "total_cost": 13.62, "first_row_cost": 13.62,
           "stream_count": 1.0, "inputs": [{"source_type": "O", "source_id": 2, "stream_count": 1.0}],
           "arguments": [], "predicates": []},
          {"operator_id": 2, "operator_type": "FETCH", "total_cost": 13.61, "first_row_cost": 13.61,
           "stream_count": 1.0,
           "inputs": [{"source_type": "O", "source_id": 3, "stream_count": 1.0},
                      {"source_type": "D", "object_schema": "APP", "object_name": "INVENTORY_ITEMS", "stream_count": 10000.0}],
           "arguments": [{"argument_type": "PREFETCH", "argument_value": "NONE"},
                         {"argument_type": "ROWLOCK", "argument_value": "SHARE"}],
           "predicates": []},
          {"operator_id": 3, "operator_type": "IXSCAN", "total_cost": 6.81, "first_row_cost": 6.81,
           "stream_count": 1.0,
           "inputs": [{"source_type": "D", "object_schema": "APP", "object_name": "INVENTORY_ITEMS_SKU_IX", "stream_count": 10000.0}],
           "arguments": [{"argument_type": "SCANDIR", "argument_value": "FORWARD"}],
           "predicates": [
             {"how_applied": "START", "relop_type": "EQ", "filter_factor": 0.0001, "predicate_text": "( Q1.SKU = ? )"},
             {"how_applied": "STOP", "relop_type": "EQ", "filter_factor": 0.0001, "predicate_text": "( Q1.SKU = ? )"}
           ]}
        ],
        "objects": [
          {"object_schema": "APP", "object_name": "INVENTORY_ITEMS", "object_type": "TA", "row_count": 10000,
           "statistics_time": "2026-12-01T03:00:11"},
          {"object_schema": "APP", "object_name": "INVENTORY_ITEMS_SKU_IX", "object_type": "IX", "row_count": 10000,
           "statistics_time": "2026-12-01T03:00:11"}
        ]
      },
      "signature": "54e5716d120d2e59",
      "collection_errors": null
    },
    "query_signature": "3f7ba038a7ed5df1",
    "statement": "SELECT quantity FROM inventory_items WHERE sku = ?",
    "metadata": {"tables": ["inventory_items"], "commands": ["SELECT"], "comments": []}
  },
  "ibm_db2": {"member": 0, "executable_id": "0100000000000000…0298", "planid": 6117420382120914521}
}
```

Field rules:

- `ddtags` is a comma-joined string from `tag_manager.get_tags(include_internal=False)`, as in FQT.
- `cloud_metadata` is `check.cloud_metadata` (`{}` for Db2 today), as SQL Server sends it.
- `db.statement`, `db.query_signature`, and the tables and commands in `db.metadata` come from
  the same `ObfuscationResult` as query metrics. Plan events set `comments` to an empty list
  because extracted comments can carry literal values. The reader avoids
  `EXPLAIN_STATEMENT.STATEMENT_TEXT`.
- `db.plan.signature` is `format(PLANID % 2**64, 'x')`, the same lowercase hex style as query
  signatures. Rows whose `PLANID` is null are skipped and counted.
- `db.plan.collection_errors` is `null`, as in SQL Server events without errors. Failed explains
  send no event.
- Definition keys are the explain table column names in lowercase, plus the containers
  `operators`, `inputs`, `arguments`, `predicates`, and `objects`. See
  [Plan definition format](#plan-definition-format-db2p-8).
- An operator's `stream_count` is the `STREAM_COUNT` of its output stream. The root has no output
  stream, so its value is its input stream's count.
- A predicate without usable text has no `predicate_text` key. It is never `null` (see
  [Agent verification](#completed-agent-plan-obfuscator-with-and-without-db2-keys-local-synthetic)).
- The `ibm_db2` block uses the activity row names and formats: `member` (integer),
  `executable_id` (hex string), and `planid` (signed integer) (`DB2P-17`).

## Decisions and tradeoffs

### Section explain, not the EXPLAIN statement (`DB2P-2`, `DB2P-11`)

`EXPLAIN PLAN FOR <text>` would compile the statement again. That costs CPU, needs the privileges
the statement needs, and can produce a different plan than the cached section. It also needs
parameter-marker handling like Postgres's prepared-statement path. `EXPLAIN_FROM_SECTION` reads
the section that ran, by the executable ID that query metrics already hold. The cost is a DBA setup
step (explain tables and grants) and less detailed costs (`DB2P-4`).

### Collect in the query metrics job (`DB2P-3`, `DB2P-7`)

The metrics job already has the changed sections, their executable IDs, and their obfuscated
text. A separate job would need a second `MON_GET_PKG_CACHE_STMT` scan, which is the most
expensive read the check does, or a thread-safe handoff between jobs. SQL Server makes the same
choice (`collect_statement_metrics_and_plans`).

- Plans run after the metrics payload is submitted, so a slow explain never delays metrics.
- The deadline is the job's start time plus `query_metrics.collection_interval`, as in SQL
  Server (`deadline = time.time() + self.collection_interval`). SQL Server lets users turn its
  deadline off (`enforce_collection_interval_deadline`); Db2 has no such option.
- Candidates are ordered by elapsed time in the interval, so a deadline cut skips the cheapest
  statements.
- The collector checks the deadline and cancel event before each explain. An explain already
  in flight can finish under the driver timeout. If cancellation arrives during that read,
  the collector rolls back without submitting the result.
- The job's `features` list is unchanged, because this milestone adds no health events.

### A separate connection with autocommit off (`DB2P-10`)

The collector owns its own `Db2Connection`. It connects lazily, only when plans are enabled, and
sets `SQL_ATTR_AUTOCOMMIT` off. Each explain runs as one unit of work: `CALL`, seven `SELECT`s,
then `ROLLBACK` in a `finally` block.

- The rollback removes the explain rows, so the Agent needs no `DELETE` privilege. Db2 rolls back
  an open unit of work when its connection drops, so a crash leaves nothing behind either.
- A separate connection keeps the metrics connection in autocommit mode. Switching modes on a
  shared connection would leave it in the wrong mode after an exception.
- The plan connection sets `SQL_ATTR_AUTOCOMMIT` off when it connects.
- The plan connection uses `query_metrics.query_timeout` as its CLI `QueryTimeout`, including
  for the driver-managed `callproc` statement. It sets `SQL_ATTR_QUERY_TIMEOUT` explicitly
  on each select.

### Plan definition format (`DB2P-8`)

There is no shared plan format: the UI parses each DBMS's native format. Db2's definition
mirrors Db2's explain model, as Oracle's mirrors `v$sql_plan`.

- Keys are the explain table column names in lowercase (`operator_type`, `total_cost`,
  `stream_count`, `how_applied`, `predicate_text`). A Db2 user recognizes them, as an Oracle user
  recognizes Oracle's. They are also distinctive: none collides with the MySQL or Postgres keys
  in the Agent plan obfuscator's global lists, which match keys at any depth.
- Operators are a flat list. Each lists its `inputs`: other operators by `source_id`, or tables
  and indexes by name. A flat list represents plans in which one operator's output feeds several
  consumers, such as a shared `TEMP`. A nested tree would duplicate that subtree.
- Costs are cumulative, as in Oracle.
- There is no format version field; other DBMSes' definitions have none. A later incompatible
  change can add one.

### `PLANID` as the plan signature (`DB2P-5`)

Db2 documents `PLANID` as the query plan ID monitor element, a hash that identifies an access
plan, and activity rows already carry it. SQL Server and Oracle also use the server's plan hash.
The spike and integration tests verify its semantics on the three supported versions.
See the [IBM monitoring element reference](https://www.ibm.com/docs/en/db2/12.1.x?topic=reference-p). Hashing our own normalized JSON (`compute_exec_plan_signature`) would
change every signature whenever the definition changes.

### One plan per (query signature, plan signature) pair (`DB2P-6`)

- `RateLimitingTTLCache(maxsize=10_000, ttl=900)` keyed by `(query_signature, plan_signature)`.
  This is SQL Server's `_seen_plans_ratelimiter` with its defaults (4 per hour, 10,000 entries).
- The collector checks membership before explaining and calls `acquire` only after a successful
  submission, as SQL Server does. A failed explain does not use the pair's slot.
- Several sections can share a pair, for example after the cache recompiles a statement or on
  another member. The collector explains the one with the most elapsed time in the interval.

### Errors and setup backoff (`DB2P-12`, `DB2P-13`)

The collector classifies the SQLCODE in the `ibm_db` exception message:

| SQLCODE | Meaning | Action |
| --- | --- | --- |
| `-219`, `-204` | Missing explain tables at call or read time | Setup backoff. |
| `-440`, `-551` | Missing routine authorization or required explain table privileges | Setup backoff. |
| `-1773` | Read-enabled HADR standby | Setup backoff, with the standby message. |
| `-20501` | Section left the package cache | Error cache. No event. |
| Connection errors (SQLSTATE class `08`) or failed rollback | Plan connection cannot be reused | Close the plan connection. Reconnect at the next collection. |
| anything else | Unexpected | Error cache. |

- **Setup backoff:** no explain for 300 seconds, and one log warning per backoff window. This
  matches the 300-second explain setup caches of Postgres (`_collection_strategy_cache`) and
  MySQL (`collection_strategy_cache_ttl`).
- **Error cache:** a `TTLCache(maxsize=5_000, ttl=86_400)` keyed by
  `(member, executable_id, insert_timestamp)`, with Postgres's `explain_errors_cache` defaults.
  A recompiled section has a new key, so it is tried again.
- Each read failure counts `dd.ibm_db2.statement_metrics.error` with
  `error:load-plan-<sqlcode>`. Failures without a SQLCODE, including encoding or submission
  errors, use `error:load-plan-unknown`. The warning includes the affected routine or table
  and the configured schema. Driver diagnostics can contain SQL values and are excluded from
  plan error logs.

### Obfuscation, and the non-blocking Agent update (`DB2P-9`, `DB2P-18`)

The check always obfuscates plans itself. The Agent plan obfuscator is an additional pass when
the running Agent supports Db2.

**Check-side obfuscation, on every Agent:**

- **Predicates:** `obfuscate_statement(text, OBFUSCATION_OPTIONS)` uses the query metrics
  lexer settings. The definition uses only `obfuscated_query`. SQL returns text only when
  `OCTET_LENGTH(PREDICATE_TEXT)` is at most 16 KiB. Python checks the UTF-8 length again.
  A longer, empty, or unobfuscatable predicate keeps its other fields and has no `predicate_text`.
- **Arguments:** SQL selects only `ARGUMENT_VALUE` (never `LONG_ARGUMENT_VALUE`), and only for
  allowlisted `ARGUMENT_TYPE`s. Python filters the allowlist again. The proposed allowlist is
  `AGGMODE`, `EARLYOUT`, `JN INPUT`, `OUTERJN`, `SCANDIR`, `PREFETCH`, `MAXPAGES`, `ROWLOCK`,
  `TABLOCK`, `TBISOLVL`, `SORTKEY`, `GROUPBYR`, `UNIQUE`, `NUMROWS`, `SPILLED`, `TQ TYPE`,
  `TQSEND`, `TQORIGIN`, `TQDEGREE`, `DEGREE`, `SCANTYPE`, `SPEED`, `JUMPSCAN`, `BITFLTR`,
  `HASHTBSZ`, `TEMPSIZE`, `MAX CARD`, `VOLATILE`, `REOPT`. It excludes `RMTQTXT`, `RSUFFIX`,
  `XPATH`, `ENVVAR`, `SQLCA`, and every type not listed.
- **Identifiers:** object names, index names, and the column names in `SORTKEY` and `GROUPBYR`
  are schema information. Other DBM plans send them too (for example the Postgres `Sort Key`).
- **Never read:** `EXPLAIN_STATEMENT.STATEMENT_TEXT`, `EXPLAIN_STREAM.COLUMN_NAMES`, and every
  `EXPLAIN_INSTANCE` column except the key, `QUERYOPT`, and `ISOLATION`.

**Agent pass, only when supported:**

- **Probe.** When the collector is created, it calls `datadog_agent.obfuscate_sql_exec_plan` on a
  fixed synthetic plan: `{"operator_type": "TBSCAN", "predicate_text": "(Q1.C1 = 'dd-probe')"}`.
  The Agent supports Db2 when the result keeps `"operator_type": "TBSCAN"`, and `predicate_text`
  is a string that is neither `"?"` nor contains `dd-probe`. Any exception means "unsupported".
  The result is cached for the collector's lifetime, because the Agent's obfuscator settings do
  not change at runtime. The collector logs the result at debug level.
- **Pass.** When supported, the collector runs `obfuscate_sql_exec_plan` with
  `normalize=False` and decodes the result back to a JSON object. The signature comes from
  `PLANID`. A failed Agent pass drops the event and leaves the rate limiter slot available.
- **Why a probe, not an Agent version check.** The probe also detects Agents whose customer
  settings replace the default key lists. On those Agents the pass would turn every Db2 value
  into `"?"`, so the check skips it and sends its own obfuscation.
- **Why the check still obfuscates first.** The Agent pass uses the Agent-wide SQL settings, not
  the Db2-aware `dbms: ibm_db2` options. Check-side obfuscation keeps Db2's string literal rules
  on every path. The local check showed that the Agent pass leaves the check's output unchanged.

**The separate Agent change.** In `pkg/collector/python/datadog_agent.go`, add to both default
settings:

- `KeepValues`: `operator_id`, `operator_type`, `total_cost`, `first_row_cost`, `stream_count`,
  `source_type`, `source_id`, `object_schema`, `object_name`, `object_type`, `argument_type`,
  `argument_value`, `how_applied`, `relop_type`, `filter_factor`, `row_count`,
  `statistics_time`, `explain_level`, `queryopt`, `isolation`. The normalize settings omit the
  cost and row keys (`total_cost`, `first_row_cost`, `stream_count`, `filter_factor`,
  `row_count`), as they omit Postgres costs and rows.
- `ObfuscateSQLValues`: `predicate_text`.
- Never the containers (`operators`, `inputs`, `arguments`, `predicates`, `objects`).
  `KeepValues` keeps a key's whole subtree, so listing a container would keep raw predicate text.
- Add a Db2 fixture to `pkg/obfuscate/testdata/json_tests.xml`.

The go-sqllexer quirks (`IS NOT ?`, `$INTERNAL_FUNC$`) are separate go-sqllexer fixes. Neither
leaks a value, and the check picks up a fix with the Agent's next go-sqllexer bump.

### Size limit (`DB2P-14`)

The collector measures each encoded event. Over 1 MB, it drops the plan and counts
`dd.ibm_db2.statement_metrics.error` with `error:plan-too-large`. 1 MB is SQL Server's
`max_plan_size_bytes` for XE plans and well under the `dbm-samples` pipeline batch limit (10 MB).

### Configuration (`DB2P-1`, `DB2P-11`)

New `execution_plans` block in `assets/configuration/spec.yaml`, next to `query_activity`. The
block name and `enabled` match Oracle's configuration:

| Option | Type | Default | Purpose |
| --- | --- | --- | --- |
| `enabled` | boolean | `false` | `DB2P-1` |
| `explain_schema` | string | unset | `DB2P-11`. Unset passes an empty string, which triggers the same lookup as `NULL` and gives the driver an output buffer. |

- Generate `config_models` and `conf.yaml.example` with `ddev validate config -s ibm_db2` and
  `ddev validate models -s ibm_db2`. Do not edit them by hand.
- `build_config` fills the defaults as it does for `query_activity`.
- The rate, deadline, and limits are module constants (`DB2P-6`, `DB2P-7`). If the rate becomes
  configurable later, Oracle's name is `execution_plans.plan_cache_retention`.

### Telemetry

Names follow SQL Server's plan telemetry under the check's existing `dd.ibm_db2.statement_metrics`
prefix, sent with `debug_stats_kwargs()`. They are internal and not in `metadata.csv`.

- `dd.ibm_db2.statement_metrics.plans_submitted.count` (count per collection).
- `dd.ibm_db2.statement_metrics.seen_plans_cache.len` (gauge).
- `dd.ibm_db2.statement_metrics.deadline_exceeded` (count).
- `dd.ibm_db2.statement_metrics.error` (count) with `error:load-plan-<sqlcode>`,
  `error:plan-too-large`, or `error:plan-no-planid`.
- `dd.ibm_db2.operation.time` with `operation:_load_plan`, from `@tracked_method` on
  `_load_plan`, as on SQL Server's `_load_plan`.

## Explain every check

| Check | Input | Component and method | Result | On failure |
| --- | --- | --- | --- | --- |
| Plans enabled | Config | `build_config`: `dbm`, `query_metrics.enabled`, `execution_plans.enabled` | Collector created or not | Plans on with metrics off: one warning, no collector |
| Agent support | Probe plan | Collector: `obfuscate_sql_exec_plan` result | Agent pass on or off | Exception: off |
| Eligible section | Changed rows | Query metrics filters `DDIGNORE`; the collector skips its unmarked procedure call, null `PLANID`, and cached section errors | Candidates | Skipped; missing `PLANID` is counted |
| Pair already sent | `(query_signature, plan_signature)` | `RateLimitingTTLCache` membership | Skip or explain | n/a |
| Deadline | Clock | Collector loop | Stop early | `deadline_exceeded` counted |
| Section explain | Executable ID, member | `EXPLAIN_FROM_SECTION` | Explain rows and key | SQLCODE table above |
| Predicate safety | `PREDICATE_TEXT` | `obfuscate_statement` | Obfuscated text | Key omitted |
| Argument safety | `ARGUMENT_TYPE` | SQL `IN` list and Python allowlist | Allowlisted arguments | Row ignored |
| Size | Encoded bytes | Collector | Event submitted | Dropped and counted |

## Sensitive or critical areas

### Privacy

**Concern:** explain output can contain literal values: predicates, reoptimization values,
remote query text, XPath, and the optimized statement.
**Protection:** the check reads only allowlisted columns and argument types, obfuscates every
predicate, takes statement text from the query metrics obfuscation, and omits text it cannot
obfuscate. An Agent with Db2 keys adds a deny-by-default pass.
**Tradeoff:** users lose some detail, such as remote query text and the optimized statement.
**Uncertainty:** real `PREDICATE_TEXT` may contain shapes the local test did not cover. The
canary tests and the wire scan cover this.

### Database load

**Concern:** each explain inserts rows, holds row locks on the explain tables until the rollback,
and writes log records.
**Protection:** each pair is explained at most once per 15 minutes, by one connection, one
explain at a time, until the deadline. In steady state, a workload with 500 distinct
(query, plan) pairs needs about 500 explains per 15 minutes, about 5.6 per 10-second collection.
**Tradeoff:** there is no per-collection count cap, to match SQL Server. After a restart or a
package cache flush, the connection explains back to back for up to the whole interval in each
collection until every active pair is covered.
**Measured load:** the isolated call and rollback samples are in
[Agent verification](#completed-assumption-spikes). The wire check measures the full plan load
and the query metrics job cadence.

### Reliability

- An exception between `CALL` and `ROLLBACK` still rolls back in `finally`. If the rollback
  itself fails, the collector closes the plan connection.
- A section evicted between the metrics read and the explain gives SQL20501. The collector caches
  the key and continues.
- The plan connection fails independently. Metrics continue.
- `ibm_db.callproc` returns `EXPLAIN_TIME` as a `datetime` with a timestamp starter value
  in the OUT parameter position. The reader binds the returned timestamp to locate precisely
  that explain request.

### Public contract

The plan event is a new event structure on the `databasequery` track. The definition keys are
also a contract with the Agent plan obfuscator's key lists. If the check adds or renames a key
before the Agent lists it, a supporting Agent turns that key's values into `"?"`. That is safe
but loses the field, so key changes land in the Agent first.

### HADR standby

A read-enabled standby cannot insert into explain tables. The check cannot tell in advance
whether an explain will fail, so the first failure starts the backoff (`DB2P-13`). The README
recommends one check instance per server, so a standby instance logs one warning every 5 minutes
and nothing else.

## Delivered changes

| File | Change |
| --- | --- |
| `datadog_checks/ibm_db2/execution_plans.py` | New: `ExecutionPlanCollector` (`collect`, `_load_plan`, probe), `build_plan_definition`, allowlists, SQLCODE classification. |
| `datadog_checks/ibm_db2/query_metrics.py` | Add `PLANID` to `STATEMENT_COUNTERS_QUERY`. After metrics submission, call the collector. Close it in `shutdown`. |
| `datadog_checks/ibm_db2/connection.py` | `autocommit` argument on `Db2Connection`. |
| `datadog_checks/ibm_db2/config.py` | Defaults for `execution_plans`. |
| `assets/configuration/spec.yaml` | `execution_plans` block, then the `ddev validate` commands above. |
| `README.md` | "Enable execution plan collection": config, `SYSINSTALLOBJECTS`, grants, standby limitation. |
| `tests/` | Unit and integration tests above. The fixture creates explain tables and the restricted user. |
| `changelog.d/<PR>.added` | After the PR exists. |

Not in this milestone: `ibm_db2.py` (no health change), `datadog_checks_base`, and the Agent
obfuscator change, which is a separate datadog-agent PR.

**Delivery slices**, following the query activity PRs (#26075 to #26078):

1. Build an obfuscated plan definition from explain rows, with the probe: pure functions and unit
   tests.
2. Read one section's explain rows inside a rolled-back unit of work: integration tests.
3. Configure opt-in plan collection: spec, models, README.
4. Collect and submit plans from the query metrics job: rate limit, deadline, errors, telemetry.

Setup SQL for the README, to verify on each version:

```sql
CALL SYSPROC.SYSINSTALLOBJECTS('EXPLAIN', 'C', CAST(NULL AS VARCHAR(128)), 'DATADOG');
GRANT EXECUTE ON PROCEDURE SYSPROC.EXPLAIN_FROM_SECTION TO USER <DATADOG_USER>;
-- For each table that SYSINSTALLOBJECTS created in schema DATADOG:
GRANT INSERT, SELECT ON TABLE DATADOG.<EXPLAIN_TABLE> TO USER <DATADOG_USER>;
```

## Remaining gaps and dependencies

This milestone provides sampling and sending only. It has no runtime dependency on another
change.

- **Separate, non-blocking:** the Agent plan obfuscator keys (above) and the go-sqllexer fixes.
  Plans are correct without them; with them, the Agent pass turns on by itself.
- **Public pipeline validation:** the handoff restricts this milestone to a local recorder.
  Staging readback and the wire repeat with an Agent containing Db2 plan keys remain deferred.
- **Review question:** should these implementation documents be added to the developer site?
  Its navigation and source directory are outside `ibm_db2/`.
- **Later milestones:** backend processing of Db2 plans (keeping the `ibm_db2` block, linking
  activity samples to plans), the UI plan view (`dbTypeSupportsExplainPlans`, a Db2 parser), MCP
  support, DBM health events, actual row counts through `EXPLAIN_FROM_ACTIVITY`, standby plans,
  and multi-member databases.

**Reversibility.** The feature is opt-in and leaves no database state. Turning
`execution_plans.enabled` off stops it; the explain tables can then be dropped with
`SYSINSTALLOBJECTS('EXPLAIN', 'D', ...)`.
