# IBM Db2 waits and blockers: DESIGN

**Status:** proposed. Nothing described here is implemented, and every check in
[Agent verification](#agent-verification) is planned.
**Spec:** [SPEC.md](SPEC.md). Decision IDs (`DB2W-n`) refer to it.

## Summary

The query activity job (`QuerySamplesCollector`, job name `query-activity`) gains three reads
after its existing activity read. All three live in `activity.py` next to the existing reader:

1. **Wait state.** `read_agent_events` reads the coordinator agents of in-flight activities from
   `MON_GET_AGENT`: event state, type, object, object name, and when the state began (`DB2W-2`).
2. **Lock waits.** `read_lock_waits` reads requester and holder pairs from `MON_GET_APPL_LOCKWAIT`
   (`DB2W-3`, `DB2W-4`).
3. **Idle blockers.** For holders with no in-flight activity, `read_idle_blockers` reads
   connection context and the most recent statement from `MON_GET_CONNECTION` and
   `MON_GET_PKG_CACHE_STMT` (`DB2W-6`).

The job then attaches wait state to each activity row by its activity identity, and lock waits
by the waiting statement. It appends the idle-blocker rows after the in-flight rows and sends the
snapshot exactly as today (`dbm_type: "activity"`, `ibm_db2_activity`).

```text
query-activity job thread (every query_activity.collection_interval)
  read_activity        MON_GET_ACTIVITY ⋈ MON_GET_CONNECTION            (existing, unchanged)
  read_agent_events    MON_GET_AGENT, coordinator agents with an activity  ─┐ attach by
  read_lock_waits      MON_GET_APPL_LOCKWAIT                               ─┤ activity / statement
  read_idle_blockers   MON_GET_CONNECTION + MON_GET_PKG_CACHE_STMT          │ identity
                       for holders with no activity row                    ─┘
  normalize + obfuscate ──► ibm_db2_activity = in-flight rows, then idle-blocker rows
```

**Model.** SQL Server's activity collector (`sqlserver/datadog_checks/sqlserver/activity.py`) is
the closest and most modern integration with blocking:

- It runs on the `DatabaseCheck` job registry and uses `TagManager` and `debug_stats_kwargs()`.
- Wait and blocker fields are on the waiting row (`wait_type`, `wait_time`, `wait_resource`,
  `blocking_session_id`). Blocker IDs share the namespace of the row ID.
- `_get_activity` collects the blocker IDs that its rows name, subtracts the sessions it already
  has, and fetches the rest with `IDLE_BLOCKING_SESSIONS_QUERY`. That query reads the connection's
  most recent statement (`most_recent_sql_handle`) and appends unmarked rows.
- Blocking is always on with activity. Its tests create real lock conflicts, including a
  three-level chain (`test_activity_nested_blocking_transactions`).

Two departures follow Db2's data:

- Db2 can report several holders for one lock wait, so blockers are a list, as in Postgres
  (`blocking_pids`), instead of SQL Server's single `blocking_session_id`.
- Db2 exposes lock waits as explicit requester and holder pairs, as MySQL 8's
  `performance_schema.data_lock_waits` does. MySQL joins that table onto activity rows; Db2 reads
  `MON_GET_APPL_LOCKWAIT` the same way.

**What stays the same.** The activity read, its filters, limits, envelope, and the existing row
fields do not change. Query metrics, FQT, and execution plans do not change. No change is needed
in `datadog_checks_base`, the Agent, the backend, or the UI, and there are no DBM health events.

**Consequential choices.**

- Each new read is a separate statement that can fail on its own. A customer who enabled query
  activity without the new grants keeps today's activity (`DB2W-10`).
- Wait and blocker fields use Db2's monitor element names (`event_type`, `lock_mode_requested`),
  as the existing activity fields do (`activity_state`, `appl_id`).

**Material limitation.** The backend ignores the new fields until a later milestone (see
[Backend and UI today](#backend-and-ui-today)). This milestone is verified at the Agent and on
the wire.

## Agent verification

The implementation does not exist, so it has not been verified. This section lists planned
checks, the claim each establishes, and where to run it.

### Environment

- **Host:** the paused workspace `db2-query-samples` (`aws:m5d.4xlarge`, x86_64, `us-east-1`).
  - The execution-plans agent uses `db2-query-metrics`. Both agents' `ddev` environments use the
    container name `ibm_db2` and port 50000, so they must not share a host while either runs.
  - The IBM Db2 images have no arm64 build, so Apple Silicon results are not trustworthy.
  - `ssh workspace-db2-query-samples` resumes the workspace automatically.
- **Db2 versions:** the check's test matrix, `11.1`, `11.5.5.1`, and `12.1.5.0` (`ibm_db2/hatch.toml`).
- **Driver:** `ibm_db` 3.2.6.
- **Revisions:** record the integrations-core and datadog-agent commits under test for each run.

### Inherited verification

- Query activity was verified end to end on staging (`/home/bits/db2-activity-staging-20261119T192430Z/RESULTS.txt`
  on `db2-query-metrics`, reported in `~/Desktop/DB2/Db2-Query-Activity-Hijinx-Handoff.md`).
- The wire format of the DBM tracks was captured from a real Agent
  (`~/Desktop/DB2/DB2-Capture-20261102/PROFILE.md`).

### Planned checks

Spike first, with a scratch script against a local Db2 container on each version, before
building on the assumptions in the SPEC:

- `DESCRIBE` the result of `MON_GET_AGENT`, `MON_GET_APPL_LOCKWAIT`, and `MON_GET_CONNECTION` on
  11.1, 11.5, and 12.1. Use only columns present on 11.1.
- With the `locked_table` fixture's scenario (one connection holds a row lock in an open unit of
  work; another runs a blocked `UPDATE`):
  - The blocked statement's coordinator agent row has the activity's `UOW_ID` and `ACTIVITY_ID`,
    `EVENT_TYPE = 'ACQUIRE'`, `EVENT_OBJECT = 'LOCK'`, and `EVENT_OBJECT_NAME` equal to the lock
    wait's `LOCK_NAME`.
  - `REQ_EXECUTABLE_ID` equals the blocked activity's `EXECUTABLE_ID`.
  - The holder has no `MON_GET_ACTIVITY` row, its `WORKLOAD_OCCURRENCE_STATE` is `UOWWAIT`, and its
    `LAST_EXECUTABLE_ID` resolves to the `UPDATE` in `MON_GET_PKG_CACHE_STMT`.
  - `AGENT_STATE_LAST_UPDATE_TIME` and `LOCK_WAIT_START_TIME` are on the same clock as
    `CURRENT TIMESTAMP`: elapsed values are non-negative and close to the real wait.
- A restricted user without `EXECUTE` on each new routine gets SQLCODE `-551`. Record the code
  for a missing column or routine on 11.1 if it differs.

Unit tests, in `tests/test_activity.py`:

- `normalize_activity` adds wait fields from an agent row and lock fields and
  `blocking_application_handles` from lock-wait rows (`DB2W-2`, `DB2W-3`, `DB2W-4`).
- Holder handles `0` and `NULL` are not listed. A wait with only unknown holders has an empty list
  (`DB2W-4`).
- Several holders of one lock produce one sorted, de-duplicated list (`DB2W-4`).
- A lock wait whose statement is not in the snapshot is dropped. A lock wait whose lock name
  differs from the agent's `EVENT_OBJECT_NAME` is dropped (`DB2W-8`).
- `normalize_idle_blocker` builds the idle-blocker row, obfuscates its statement, and omits the
  statement fields when the text is gone (`DB2W-6`, `DB2W-9`).
- Idle-blocker rows come after in-flight rows and are dropped first at the byte limit
  (`DB2W-11`).
- A `-551` or `-440` from any new read leaves the snapshot otherwise unchanged, logs one warning,
  and skips that read for 300 seconds (`DB2W-10`).

Integration tests, in `tests/test_activity_integration.py`, through
`ddev --no-interactive test ibm_db2` on the workspace for each version:

- Extend the existing `locked_table` scenario (`test_query_activity_e2e`):
  - The blocked row carries `event_type: "ACQUIRE"`, `event_object: "LOCK"`, the lock fields, and
    the holder's handle in `blocking_application_handles`.
  - The holder appears once, as an idle-blocker row with `workload_occurrence_state: "UOWWAIT"`
    and its obfuscated `UPDATE`.
  - After the holder rolls back, the next snapshot has neither the lock fields nor the
    idle-blocker row.
- A three-connection chain, modeled on SQL Server's `test_activity_nested_blocking_transactions`:
  the middle row lists the root's handle, the last row lists the middle one's, and the root is an
  idle-blocker row (`DB2W-7`).
- A restricted user with only the existing activity grants gets today's snapshot with no wait or
  blocker fields and no failure. Adding the two grants adds the fields (`DB2W-10`).
- The HADR environment (`tests/test_hadr.py`, the only test file HADR environments collect)
  keeps collecting activity on the standby.

Wire, reusing the November 2 capture tooling (`~/Desktop/DB2/DB2-Capture-20261102/tooling/`):

- Run the Agent built from the branch with every endpoint pointed at `recorder.py`, with query
  activity on. Run the orders inventory workload (`DataDog/dbm` `local-dev/db2`), whose
  `SELECT ... FOR UPDATE WITH RS USE AND KEEP UPDATE LOCKS` creates real lock waits, for one
  hour.
- Confirm that `/api/v2/dbmactivity` snapshots carry wait fields on in-flight rows, blocker lists
  on waiting rows, and idle-blocker rows. Confirm that every listed handle matches another row in
  the same snapshot, unless that holder is unknown.
- Scan every recorded request body for the workload's canary literals (`DB2W-9`).
- Record the job's run time and the rows read by each new statement, with the restricted user and
  the instance owner.

### Not verified by this plan

- Backend and UI handling, which are out of scope.
- pureScale and DPF holders on other members (`DB2W-13`).
- Heavy lock contention at customer scale. The workspace workload is small.

## Current system

**The activity job.** `QuerySamplesCollector` (`query_samples.py`) is a `DBMAsyncJob` registered
through `register_async_job`, with its own `Db2Connection`. Each run:

1. Calls `read_activity` (`activity.py`). It runs `ACTIVITY_QUERY`, which reads
   `MON_GET_ACTIVITY(NULL, -1)` with a left join to `MON_GET_CONNECTION(NULL, -1, 0)`. It excludes
   the job's own connection (`MON_GET_APPLICATION_HANDLE()`), orders rows oldest first, and reads
   at most 1,001 rows to detect the 1,000-row limit. It truncates statement text to 16 KiB.
2. Calls `normalize_activity` on each row. It requires statement text, both timestamps, and the
   identity columns (`member`, `application_handle`, `appl_id`, `uow_id`, `activity_id`). It
   obfuscates the statement with `obfuscate_statement` and `OBFUSCATION_OPTIONS`, and copies
   allowlisted context columns. Optional fields appear only when present.
3. Adds rows to the payload until the 20 MB limit (`ACTIVITY_PAYLOAD_MAX_BYTES`), emits the
   `dd.ibm_db2.query_activity.*` gauges, and sends the snapshot with
   `database_monitoring_query_activity`.

Each activity row already carries `executable_id` (hex) and `planid`.

**Db2 sources.** All are point-in-time table functions in `SYSPROC`, with no `PUBLIC` privilege
by default:

- [`MON_GET_AGENT(service_superclass, service_subclass, application_handle, member)`](https://www.ibm.com/docs/en/db2/11.5.x?topic=mpf-mon-get-agent-list-agents-fenced-mode-processes-system-entities-database)
  returns one row per agent. Coordinator agents (`AGENT_TYPE = 'COORDINATOR'`) carry
  `APPLICATION_HANDLE`, `UOW_ID`, `ACTIVITY_ID`, `EVENT_STATE`, `EVENT_TYPE`, `EVENT_OBJECT`,
  `EVENT_OBJECT_NAME`, and `AGENT_STATE_LAST_UPDATE_TIME`. A lock wait appears as `IDLE` /
  `ACQUIRE` / `LOCK` with the lock name. Authorization: `EXECUTE`, `DATAACCESS`, `DBADM`,
  `SQLADM`, or `WLMADM`.
- [`MON_GET_APPL_LOCKWAIT(application_handle, member, system_appls)`](https://www.ibm.com/docs/en/db2/12.1.x?topic=mpf-mon-get-appl-lockwait-table-function-get-information-about-locks-which-application-is-waiting)
  returns lock waits with `REQ_APPLICATION_HANDLE`, `REQ_MEMBER`, `REQ_EXECUTABLE_ID`,
  `HLD_APPLICATION_HANDLE`, `HLD_MEMBER`, `LOCK_NAME`, `LOCK_OBJECT_TYPE`, `LOCK_MODE`,
  `LOCK_MODE_REQUESTED`, and `LOCK_WAIT_START_TIME`.
  - `HLD_APPLICATION_HANDLE` is `0` when the holder no longer exists (for example a rollback after
    a crash) and `NULL` when the holder is unknown or the wait is global.
  - Lock state needs no monitor switch.
  - Authorization: `EXECUTE`, `DATAACCESS`, `DBADM`, or `SQLADM`.
- [`MON_GET_CONNECTION`](https://www.ibm.com/support/knowledgecenter/SSEPGG_11.1.0/com.ibm.db2.luw.sql.rtn.doc/doc/r0053938.html)
  (already granted for activity) carries `WORKLOAD_OCCURRENCE_STATE` (`UOWWAIT` means waiting for
  the client), `UOW_START_TIME`, `LAST_EXECUTABLE_ID`, and `LAST_REQUEST_TYPE`. It has no `UOW_ID`.
- `SYSIBMADM.MON_LOCKWAITS` combines these sources but returns raw holder and requester SQL
  (`HLD_CURRENT_STMT_TEXT`, `REQ_STMT_TEXT`). The design does not use it (`DB2W-9`).

### Backend and UI today

This milestone changes neither. These facts explain what happens to the new fields and constrain
their shape. They were read from `dd-go` `origin/prod` `17ab457e14e5`, `web-ui` `origin/preprod`
`412d595ce2cf`, and `logs-backend` `origin/prod` `1fa4476aa313` (2026-12-08).

- **Db2 today.** The Db2 activity decoder (`IbmDb2ActivityContext` and `IbmDb2ActivityRow` in
  `dbm-events-processor/decoder/payloads.go`) has no wait or blocker fields.
  - Unknown fields are dropped silently: `json.Unmarshal` without `DisallowUnknownFields`, and the
    output is re-marshalled from typed structs.
  - Rows without `statement`, `member`, `application_handle`, `uow_id`, or `activity_id` are dropped
    (`activityprocessor/ibmdb2_events.go`). That includes idle-blocker rows.
  - A field later added to `IbmDb2ActivityContext` appears at `@ibm_db2.<field>` with no other
    change.
- **The generic model.** For Postgres, MySQL, SQL Server, and Oracle, the processor builds a
  blocking graph per snapshot. Each one is keyed by a single integer session ID per row, with
  native blocker IDs: Postgres `pid` with the list `blocking_pids`, or SQL Server `id` with the
  scalar `blocking_session_id`.
  - It writes generic fields: `db.wait_event`, `db.wait_event_type`, `db.wait_duration` (ns),
    `db.is_waiting`, `db.is_blocking`, `db.blockers`, `db.waiters`, and `db.root_blocker`.
  - Postgres turns a blocker with no row into a root node with `N/A` values.
- **Shape this design fits.** `application_handle` is a stable integer session ID on every row,
  including idle-blocker rows. `blocking_application_handles` is a list like `blocking_pids`.
  `event_*` and `event_elapsed_ns` can map to `db.wait_event*` and `db.wait_duration`.
- **UI.** All Db2 activity, waiting, blocking, and samples views are hidden
  (`lib/db-types/featureSupport.ts`). The UI reads the generic `db.*` fields, plus per-engine
  getters for session and blocker IDs that know only the four engines above.
- **Facets.** The `ibm_db2.*` facets from `logs-backend` #19706 include `application_handle`
  (LONG). The generic blocker ID facets are INTEGER, and the UI types those IDs as JavaScript
  numbers. Db2 handles above 2^53 are a backend and UI concern for the later milestone.

## Worked example

Hypothetical. Application 41 ran `UPDATE inventory_items SET quantity = ? WHERE sku = ?` in an open
unit of work and is waiting for its client. Application 57 runs the orders workload's
`SELECT quantity FROM inventory_items WHERE sku = ? FOR UPDATE ...` on the same row and waits.

1. **`read_activity`** returns one row for application 57, activity `(uow_id 3, activity_id 1)`,
   `executable_id 0100…02a1`. Application 41 has no activity, so it has no row.
2. **`read_agent_events`** returns the coordinator agent of 57 for `(3, 1)`: `EVENT_STATE = IDLE`,
   `EVENT_TYPE = ACQUIRE`, `EVENT_OBJECT = LOCK`, `EVENT_OBJECT_NAME = 0002000E000000000000A00052`,
   last updated 4.2 seconds ago.
3. **`read_lock_waits`** returns one row: requester 57, `REQ_EXECUTABLE_ID 0100…02a1`, holder 41,
   the same lock name, `LOCK_OBJECT_TYPE = ROW`, `LOCK_MODE_REQUESTED = U`, waiting since 4.2
   seconds ago.
4. **Attach.** The lock wait's requester, member, and executable ID match the row for 57, and its
   lock name matches the agent's event object name, so the row gets the wait and lock fields and
   `blocking_application_handles: [41]`.
5. **Idle blockers.** Holder 41 has no row. `read_idle_blockers` returns its connection context,
   `WORKLOAD_OCCURRENCE_STATE = UOWWAIT`, `LAST_REQUEST_TYPE = EXECUTE`, and its
   `LAST_EXECUTABLE_ID`, whose text resolves to the `UPDATE` in the package cache.
6. **Send.** The snapshot carries the row for 57, then the idle-blocker row for 41.

## Activity row contract

The envelope is unchanged. New fields on in-flight rows, all optional:

```json
{
  "statement": "SELECT quantity FROM inventory_items WHERE sku = ? FOR UPDATE WITH RS USE AND KEEP UPDATE LOCKS",
  "query_signature": "8c1d4e0f2a7b9d31",
  "member": 0, "application_handle": 57, "appl_id": "10.1.4.27.50123.261209040001",
  "uow_id": 3, "activity_id": 1, "activity_state": "EXECUTING",
  "elapsed_ns": 4213000000, "local_start_time": "2026-12-09T04:00:01.120000",
  "executable_id": "0100000000000000…02a1", "planid": 6117420382120914521,

  "event_state": "IDLE",
  "event_type": "ACQUIRE",
  "event_object": "LOCK",
  "event_object_name": "0002000E000000000000A00052",
  "event_elapsed_ns": 4198000000,

  "lock_name": "0002000E000000000000A00052",
  "lock_object_type": "ROW",
  "lock_mode_requested": "U",
  "lock_wait_elapsed_ns": 4198000000,
  "blocking_application_handles": [41]
}
```

An idle-blocker row:

```json
{
  "statement": "UPDATE inventory_items SET quantity = ? WHERE sku = ?",
  "query_signature": "2f9e61b0c4d8a713",
  "dd_tables": ["inventory_items"], "dd_commands": ["UPDATE"], "dd_comments": [],
  "query_truncated": "not_truncated",
  "database_name": "orders",
  "member": 0, "application_handle": 41, "appl_id": "10.1.4.27.50119.261209035958",
  "workload_occurrence_state": "UOWWAIT",
  "uow_start_time": "2026-12-09T03:59:58.004000",
  "last_request_type": "EXECUTE",
  "session_auth_id": "SHOPIST", "application_name": "orders",
  "connection_start_time": "2026-12-09T03:12:40"
}
```

Field rules:

- Names are Db2 monitor element names in lowercase, like the existing activity fields.
  `blocking_application_handles` is the exception: Db2 has no plural element, so the name
  follows Postgres's `blocking_pids`.
- Elapsed values are nanoseconds, computed like `elapsed_ns`: the statement's observation time
  minus the Db2 timestamp, both from the server clock. A negative value omits the field.
- `blocking_application_handles` is present only on rows with a lock wait, sorted ascending, with
  `0` and `NULL` holders removed.
- `lock_mode_requested` is the requester's mode. Holder modes are not sent (deferred in the
  SPEC).
- An idle-blocker row has no `activity_id`, `activity_state`, `local_start_time`, `elapsed_ns`, or
  wait fields. Like SQL Server's idle-blocker rows, it has no explicit marker; its
  `workload_occurrence_state` and the missing activity fields identify it. Its statement fields
  are absent when the package cache no longer has the text.
- `event_object_name` is sent only for `LOCK`, `WLM_QUEUE`, `LATCH`, `TQ_SEND`, and `TQ_RECEIVE`,
  the objects whose name Db2 documents. `EVENT_OBJECT_DETAILS` is never read.

## Decisions and tradeoffs

### Always on with activity (`DB2W-1`, `DB2W-10`)

SQL Server and Postgres send blockers whenever they send activity. MySQL gates them behind
`query_activity.collect_blocking_queries` (default `false`), and Ethan's July design proposed the
same flag for Db2. This design follows SQL Server:

- Activity is already opt-in for Db2, so a second switch adds configuration without protecting
  anyone who has not opted in.
- The real risk of always-on is an existing activity user who lacks the new grants. Separate
  statements with their own failure handling remove that risk (below).
- Revisit this if the wire run shows the new reads cost enough to justify a switch.

### Separate statements, each allowed to fail (`DB2W-10`)

Joining `MON_GET_AGENT` and `MON_GET_APPL_LOCKWAIT` into `ACTIVITY_QUERY` would read everything in
one statement. However, one missing grant would then fail the whole activity read, which works
today. So each new read is its own statement:

- A `-551` (privilege) or `-440` (routine not found) from a read starts a 300-second backoff for
  that read only. The job logs one warning per window with the SQLCODE and routine. This matches
  the 300-second explain setup caches in Postgres (`_collection_strategy_cache`) and MySQL
  (`collection_strategy_cache_ttl`).
- A `-206` (column not found) is handled the same way, so an older fix pack degrades instead of
  failing.
- Any other error from a new read is logged and counted, and the snapshot is sent without that
  read's fields.
- Connection errors propagate as they do from `read_activity` today.
- Every statement sets `SQL_ATTR_QUERY_TIMEOUT` to `ACTIVITY_QUERY_TIMEOUT` (5 seconds) and is freed
  in a `finally` block, as `read_activity` does.

The cost is up to three more round trips per collection. The reads happen at slightly different
moments, which the identity checks below handle.

### Attaching wait state and lock waits (`DB2W-2`, `DB2W-3`, `DB2W-8`)

- **Agent rows** attach to the activity row with the same `(member, application_handle, uow_id,
  activity_id)`. `read_agent_events` reads
  `MON_GET_AGENT(NULL, NULL, NULL, -1)` filtered to `AGENT_TYPE = 'COORDINATOR'` and
  `ACTIVITY_ID > 0`, so it returns about as many rows as there are activities.
- **Lock waits** attach to the activity row with the same `(member, application_handle,
  executable_id)` as `(REQ_MEMBER, REQ_APPLICATION_HANDLE, REQ_EXECUTABLE_ID)`. The executable ID
  picks the right statement when a routine runs nested activities on one connection.
- **Consistency check.** When the row has agent data, a lock wait attaches only if its
  `LOCK_NAME` equals the agent's `EVENT_OBJECT_NAME`. A wait that ended between the reads is
  dropped. Without agent data (for example no `MON_GET_AGENT` grant), the identity match alone
  decides.
- `read_lock_waits` reads `MON_GET_APPL_LOCKWAIT(NULL, -1)`, the same member scope as
  `read_activity`, with `FETCH FIRST 1001 ROWS ONLY` to detect the 1,000-row limit (`DB2W-11`).
  System applications are excluded by the function's default.

### Idle blockers (`DB2W-6`, `DB2W-11`)

This is SQL Server's `_get_activity` rule applied to Db2:

1. Collect the known holder handles from the attached lock waits.
2. Subtract the handles that have an activity row.
3. If any remain, `read_idle_blockers` reads them in one statement: a `VALUES` list of handles
   joined to `MON_GET_CONNECTION(handle, -1)`, the same per-key pattern as
   `STATEMENT_TEXT_LOOKUP_QUERY` in `query_metrics.py`. A second statement resolves
   `LAST_EXECUTABLE_ID` to text through `MON_GET_PKG_CACHE_STMT(NULL, executable_id, NULL, -1)`,
   truncated to 16 KiB as activity text is.
4. `normalize_idle_blocker` builds each row and obfuscates the statement with
   `obfuscate_statement` and `OBFUSCATION_OPTIONS`.

- There is no recursion: an idle blocker does not wait, so it cannot name further holders.
- Idle blockers are at most the distinct holders of at most 1,000 lock waits.
- They are appended after the in-flight rows. The existing byte-limit loop therefore drops them
  first, as SQL Server's sort places idle blockers last.
- `MON_GET_PKG_CACHE_STMT` is already granted for query metrics. Without it, idle-blocker rows
  are sent without statement fields.
- `MON_GET_UNIT_OF_WORK` would add `UOW_ID`, but needs another grant. The row is identified by
  `(member, application_handle, uow_start_time)` instead.

### Field names and shape (`DB2W-2` to `DB2W-5`)

- Db2 monitor element names keep the row consistent with the existing fields, and a Db2 user can
  look them up in IBM's documentation.
- A list of blockers matches Db2's data, where a shared lock can have several holders. Postgres
  sends `blocking_pids` the same way.
- Holder modes are omitted because several holders can hold different modes. Sending them needs a
  list of objects, which can come later without changing these fields.

### Telemetry

Under the existing `dd.ibm_db2.query_activity` prefix, sent with `debug_stats_kwargs()`:

- Gauges per collection: `lock_waits` (rows read), `lock_wait_row_limit` (`1` when the limit was
  hit), `blocked_rows` (rows with a blocker list), and `idle_blockers` (rows added).
- `dd.ibm_db2.query_activity.error` (count) with `source:agent_events|lock_waits|idle_blockers`
  and `sqlcode:<n>`.
- `dd.ibm_db2.operation.time` from `@tracked_method` on the three new readers, as SQL Server
  tracks `_get_idle_blocking_sessions`.

## Explain every check

| Check | Input | Component and method | Result | On failure |
| --- | --- | --- | --- | --- |
| Read allowed | Previous SQLCODE for this read | Job: per-read backoff state | Read runs or is skipped | Skipped for 300 s after `-551`, `-440`, or `-206` |
| Agent belongs to row | Agent row, activity row | Match on member, handle, UOW ID, activity ID | Wait fields attached | Agent row ignored |
| Lock wait belongs to row | Lock-wait row, activity row | Match on member, handle, executable ID | Lock fields and blocker list attached | Lock wait dropped |
| Same lock | Lock name, agent event object name | String equality when agent data exists | Attachment confirmed | Lock wait dropped |
| Known holder | `HLD_APPLICATION_HANDLE` | Not `NULL`, greater than 0 | Handle listed | Handle omitted |
| Idle blocker needed | Holder handles, row handles | Set difference | Idle-blocker read | No read |
| Elapsed sane | Db2 timestamp, observation time | Difference is non-negative | Elapsed field set | Field omitted |
| Size | Encoded rows | Existing byte-limit loop | Row added | Remaining rows dropped; `payload_limit` gauge |

## Sensitive or critical areas

### Privacy

**Concern:** lock-wait views can expose raw SQL of holders and requesters.
**Protection:** the design reads table functions, not `MON_LOCKWAITS`. The only holder SQL is the
most recent statement, obfuscated by the same path as activity text. Lock names, threshold names,
and latch names are identifiers. `EVENT_OBJECT_DETAILS` is not read.
**Uncertainty:** whether a customer considers threshold names sensitive. They are names that a DBA
configured, like table names.

### Database load

**Concern:** three more monitoring reads every 10 seconds. All of them read table functions; the
check creates no event monitor and changes no monitoring configuration (`DB2W-12`).
**Protection:** `MON_GET_APPL_LOCKWAIT` returns only waiting applications. The agent read is
filtered to coordinators with an activity. The idle-blocker reads run only when an idle holder
exists. Every statement has a 5-second timeout.
**Uncertainty:** `MON_GET_AGENT` scans every agent before the filter applies. The wire run measures
the cost on a busy instance.

### Compatibility

Existing activity users without the new grants get today's snapshot and one warning every 5
minutes. Existing fields and the envelope are unchanged, so today's backend keeps processing
activity as before.

### Public contract

The new row fields are a new public structure. They should be reviewed with the backend owner
before the backend change that stores them.

## Proposed changes

| File | Change |
| --- | --- |
| `datadog_checks/ibm_db2/activity.py` | New readers `read_agent_events`, `read_lock_waits`, and `read_idle_blockers`; attach logic; `normalize_idle_blocker`; new field handling in `normalize_activity`. |
| `datadog_checks/ibm_db2/query_samples.py` | Call the new readers, apply per-read backoff, append idle-blocker rows, emit the new gauges. |
| `README.md` | Query activity section: the two new grants and what waits and blockers add. |
| `tests/test_activity.py`, `tests/test_activity_integration.py`, `tests/test_hadr.py` | Tests above. |
| `changelog.d/<PR>.added` | After the PR exists. |

No configuration change, so `spec.yaml` and the config models stay unchanged.

**Delivery slices**, following the query activity PRs (#26075 to #26078):

1. Normalize wait state, lock waits, and idle blockers from rows: pure functions and unit tests.
2. Read agent events, lock waits, and idle blockers with bounded statements: integration tests.
3. Attach and send them from the activity job, with per-read backoff and telemetry.
4. Document the grants.

Grants for the README:

```sql
GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_AGENT TO USER <DATADOG_USER>;
GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_APPL_LOCKWAIT TO USER <DATADOG_USER>;
```

## Remaining gaps and dependencies

- **Later milestones:**
  - Backend (`dd-go`): Db2 decoder fields, a Db2 blocking-graph builder, wait-event mapping, and
    accepting idle-blocker rows without `activity_id`.
  - UI (`web-ui`): enable the four Db2 activity flags, and add Db2 to the session-ID and
    blocker-ID getters.
  - Facets for the new fields, MCP support, and DBM health events.
- **Unverified assumptions:** the agent and lock-wait identity matches, `LAST_EXECUTABLE_ID` for
  idle connections, timestamp clocks, and the 11.1 column set. The spike covers each one.
- **Deferred in the SPEC:** event-monitor history, deadlock graphs, table names from lock names,
  holder modes, and lock or wait metrics.

**Reversibility.** Waits and blockers leave no database state. Disabling query activity stops
them; revoking the two grants returns activity to today's behavior.
