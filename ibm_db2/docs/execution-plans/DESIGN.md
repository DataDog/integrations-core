# IBM Db2 execution plans: DESIGN

**Status:** proposed. Nothing described here is implemented. Two local obfuscator checks are
complete; every other check in [Agent verification](#agent-verification) is planned.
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

The implementation does not exist, so it has not been verified. Two design assumptions were
checked locally (below). The rest of this section lists planned checks, the claim each
establishes, and where to run it.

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

- **Host:** the paused workspace `db2-query-metrics` (`aws:m5d.4xlarge`, x86_64, `us-east-1`).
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

### Planned checks

Unit tests, in a new `tests/test_execution_plans.py`, with explain rows captured from real Db2:

- `build_plan_definition` reproduces the operator graph, costs, estimated rows, objects, and
  allowlisted arguments (`DB2P-8`).
- A canary literal in a predicate, in a trailing reoptimization comment (`/* 'canary' */`), and
  in a non-allowlisted argument does not appear anywhere in the encoded event (`DB2P-9`).
- A predicate that the obfuscator rejects, or that is longer than 16 KiB, has no
  `predicate_text` key.
- The probe reports "supported" only when a fake `obfuscate_sql_exec_plan` keeps
  `operator_type` and obfuscates `predicate_text`. The real stub, which returns its input,
  reports "unsupported". The definition is passed to the Agent only when supported (`DB2P-18`).
- The rate limiter sends a (query signature, plan signature) pair once per 15 minutes. A failed
  explain does not consume the pair's slot (`DB2P-6`).
- Collection stops at the deadline, most elapsed time first (`DB2P-7`).
- SQLCODE classification: `-219`, `-551`, and the standby code start the setup backoff, and
  `-20501` and other errors add the section to the error cache (`DB2P-12`, `DB2P-13`).
- Plans over 1 MB are dropped and counted (`DB2P-14`).
- The envelope matches the [plan event contract](#plan-event-contract).

Integration tests, in a new `tests/test_execution_plans_integration.py`, through
`ddev --no-interactive test ibm_db2` on the workspace for each version:

- The fixture creates explain tables in schema `DATADOG` with `SYSINSTALLOBJECTS`. It grants a
  restricted monitoring user only the privileges in `DB2P-11`; that user has no `SELECT` on
  application tables.
- An indexed point lookup produces an `IXSCAN` → `FETCH` → `RETURN` plan. A query without a
  usable index produces a `TBSCAN`. A two-table join produces a join operator (`DB2P-2`, `DB2P-8`).
- After a check run, `SELECT COUNT(*)` on every explain table returns 0 (`DB2P-10`).
- Two statements that differ only in literal values, and get the same access plan, share a
  `PLANID`. After `CREATE INDEX`, `RUNSTATS`, and `FLUSH PACKAGE CACHE DYNAMIC`, the statement
  gets a new section and a new `PLANID` (`DB2P-5`, assumption in SPEC).
- `FLUSH PACKAGE CACHE DYNAMIC` between the metrics read and the explain gives SQL20501 and no
  event (`DB2P-2`).
- Without explain tables, query metrics are still submitted, the check logs one warning, and no
  plan is attempted again for 5 minutes (`DB2P-12`).
- Without `EXECUTE` on `EXPLAIN_FROM_SECTION`, the same holds (`DB2P-12`).
- On the HADR fixture (`tests/docker/docker-compose-hadr.yaml`), the standby logs the warning
  and produces no plans (`DB2P-13`). HADR environments collect only `tests/test_hadr.py`
  (`tests/conftest.py`), so this test belongs there.

Ground truth, independent of the Agent, on the workspace:

- As the instance owner, explain the same executable ID into a scratch schema, commit, and run
  `db2exfmt`. Compare operator IDs, types, cumulative total costs, and estimated rows with the
  event. This checks the definition against IBM's own formatter.

Wire and track, reusing the November 2 capture tooling (`~/Desktop/DB2/DB2-Capture-20261102/tooling/`):

- Run the Agent built from the branch with every endpoint pointed at `recorder.py`. Run the
  orders inventory workload (`DataDog/dbm` `local-dev/db2`, `make up/db2-app V=11.5`) for one hour.
  Confirm that `/api/v2/databasequery` receives `dbm_type: "plan"` events, and that their
  `db.query_signature` values match `ibm_db2_rows` in `/api/v2/dbmmetrics`. With query activity
  on, confirm that `ibm_db2.planid` in plan events matches `planid` in activity rows (`DB2P-5`,
  `DB2P-17`).
- The `local-dev/db2` Agent connects as the instance owner, which has `DBADM`. Run one capture
  as that user, so that predicate text carries reoptimization values. Run one as the restricted
  user from the integration fixture. Scan every recorded request body for the workload's canary
  literals; the scan must pass for both (`DB2P-9`).
- Record `dd.ibm_db2.operation.time` for the plan load, plans per hour, and the metrics job's run
  time with plans on and off (`DB2P-7`).
- Optionally, send to staging (`datad0g.com`) from an org with `dbm_include_beta_dbms_ibm_db2`.
  Today's backend stores Db2 plan events with no change (see
  [Backend and UI today](#backend-and-ui-today)). Read them back from the `databasequery`
  track with `source:ibm_db2 @dbm_type:plan`, and check `@db.plan.signature` and
  `@db.query_signature`.
- When an Agent build with the Db2 obfuscator keys exists, repeat one wire capture with it and
  compare the plan events with the first capture. They must differ only in timestamps and
  workload-dependent values (`DB2P-18`).

### Not verified by this plan

- pureScale, DPF, and Db2 for z/OS or i (out of scope, `DB2P-15`).
- Plan quality on very large customer workloads. The workspace workload is small.

## Current system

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
5. **Read.** Seven `SELECT`s filter each explain table by those five values and
   `EXPLAIN_LEVEL = 'S'`. They return:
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
- `db.statement`, `db.query_signature`, and `db.metadata` are the `ObfuscationResult` that query
  metrics resolved for the section. The collector never reads `EXPLAIN_STATEMENT.STATEMENT_TEXT`.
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
- The job checks its cancel event (`self._cancel_event.is_set()`) before each explain, so a
  cancelled check stops promptly.
- The job's `features` list is unchanged, because this milestone adds no health events.

### A separate connection with autocommit off (`DB2P-10`)

The collector owns its own `Db2Connection`. It connects lazily, only when plans are enabled, and
sets `SQL_ATTR_AUTOCOMMIT` off. Each explain runs as one unit of work: `CALL`, seven `SELECT`s,
then `ROLLBACK` in a `finally` block.

- The rollback removes the explain rows, so the Agent needs no `DELETE` privilege. Db2 rolls back
  an open unit of work when its connection drops, so a crash leaves nothing behind either.
- A separate connection keeps the metrics connection in autocommit mode. Switching modes on a
  shared connection would leave it in the wrong mode after an exception.
- `Db2Connection` gains an `autocommit` constructor argument. The default stays `True`.
- Every statement sets `SQL_ATTR_QUERY_TIMEOUT` to `query_metrics.query_timeout`.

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
The element's reference page could not be fetched for this design, so the integration tests
verify its semantics. Hashing our own normalized JSON (`compute_exec_plan_signature`) would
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
| `-219` | Explain tables not found in `explain_schema` | Setup backoff. |
| `-551` | Missing `EXECUTE` on the routine or `INSERT` on the explain tables | Setup backoff. |
| `-1773` (to confirm) | Read-enabled HADR standby | Setup backoff, with the standby message. |
| `-20501` | Section left the package cache | Error cache. No event. |
| connection errors | Connection lost | Close the plan connection. Reconnect at the next collection. |
| anything else | Unexpected | Error cache. |

- **Setup backoff:** no explain for 300 seconds, and one log warning per backoff window. This
  matches the 300-second explain setup caches of Postgres (`_collection_strategy_cache`) and
  MySQL (`collection_strategy_cache_ttl`).
- **Error cache:** a `TTLCache(maxsize=5_000, ttl=86_400)` keyed by
  `(member, executable_id, insert_timestamp)`, with Postgres's `explain_errors_cache` defaults.
  A recompiled section has a new key, so it is tried again.
- Every failure is counted as `dd.ibm_db2.statement_metrics.error` with
  `error:load-plan-<sqlcode>`, following SQL Server's `error:load-plan-<type>`.

### Obfuscation, and the non-blocking Agent update (`DB2P-9`, `DB2P-18`)

The check always obfuscates plans itself. The Agent plan obfuscator is an additional pass when
the running Agent supports Db2.

**Check-side obfuscation, on every Agent:**

- **Predicates:** `obfuscate_statement(text, OBFUSCATION_OPTIONS)`, the options query metrics
  use. Only `obfuscated_query` is used, so a reoptimization comment cannot surface through
  metadata. SQL reads at most 16 KiB of `PREDICATE_TEXT`, the check's limit for activity text. A
  longer, empty, or unobfuscatable predicate keeps its other fields and has no `predicate_text`.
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
- **Pass.** When supported, the collector replaces the definition with
  `obfuscate_sql_exec_plan(json.dumps(definition))` (`normalize=False`, as Postgres and MySQL
  use for the sent definition). The normalized form is not needed, because the signature comes
  from `PLANID`.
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
| `explain_schema` | string | unset | `DB2P-11`. Passed as `explain_schema`; unset passes `NULL`. |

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
| Eligible section | Changed rows | Collector: resolved, not `DDIGNORE`, `PLANID` not null, not in the error cache | Candidates | Skipped; no `PLANID` is counted |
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
**Uncertainty:** the explain latency is not measured yet. If the wire run shows a harmful burst,
add a per-collection cap.

### Reliability

- An exception between `CALL` and `ROLLBACK` still rolls back in `finally`. If the rollback
  itself fails, the collector closes the plan connection.
- A section evicted between the metrics read and the explain gives SQL20501. The collector caches
  the key and continues.
- The plan connection fails independently. Metrics continue.
- `EXPLAIN_FROM_SECTION` OUT parameters through `ibm_db.callproc` are unverified for the
  `TIMESTAMP` output. If `callproc` cannot return it, prepare `CALL` with `ibm_db.bind_param` and
  `SQL_PARAM_OUTPUT`.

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

## Proposed changes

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
- **Unverified assumptions:** `PLANID` semantics, rollback behavior, `callproc` OUT parameters,
  the standby SQLCODE, explain latency, and go-sqllexer on real predicate text. The planned
  checks cover each one.
- **Later milestones:** backend processing of Db2 plans (keeping the `ibm_db2` block, linking
  activity samples to plans), the UI plan view (`dbTypeSupportsExplainPlans`, a Db2 parser), MCP
  support, DBM health events, actual row counts through `EXPLAIN_FROM_ACTIVITY`, standby plans,
  and multi-member databases.

**Reversibility.** The feature is opt-in and leaves no database state. Turning
`execution_plans.enabled` off stops it; the explain tables can then be dropped with
`SYSINSTALLOBJECTS('EXPLAIN', 'D', ...)`.
