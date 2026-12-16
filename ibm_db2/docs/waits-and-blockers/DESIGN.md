# IBM Db2 waits and blockers: DESIGN

[Spec](SPEC.md)

## Collection

The collector (`QuerySamplesCollector`) reads one enriched activity snapshot, then fetches idle
holders missing from the in-flight rows. The main query joins live activity, coordinator state,
and lock waits. This follows [MySQL's activity query](https://github.com/DataDog/integrations-core/blob/master/mysql/datadog_checks/mysql/activity.py)
and [IBM's lock-wait collection](https://www.ibm.com/docs/en/db2-data-mgr-console/3.1.x?topic=metrics-blocking-waiting-connections).
The targeted idle-holder read follows [SQL Server's activity collector](https://github.com/DataDog/integrations-core/blob/master/sqlserver/datadog_checks/sqlserver/activity.py)
(`DB2W-1`, `DB2W-6`).

### Matching observations (`DB2W-2`–`DB2W-5`, `DB2W-8`, `DB2W-11`)

- The query selects the oldest 1,000 activity rows and up to 1,000 lock-wait rows. Each input
  fetches one extra row to detect truncation. Coordinator events from `MON_GET_AGENT` join on
  member, application handle, unit of work, and activity ID.
- `MON_GET_APPL_LOCKWAIT` supplies the requester, lock, and holder. A wait can match an activity
  on member, application handle, and executable ID when the lock wait began between the activity
  start and the observation timestamp. Accept one matching execution per wait and one distinct
  lock per execution. Emit coordinator events independently of this match.
- A truncated activity or lock-wait read can hide a competing match. In that case emit the
  sampled activity and coordinator state with lock details omitted. The sort and limits apply
  to activity rows independently of how many holders a lock has.
- Aggregate distinct positive holder handles on the requester's member. After applying the
  payload limit, keep links only to rows that were emitted. A matched wait with no emitted
  holder has an empty list. Postgres also sends a list of blocker IDs.

The monitoring functions observe live state. Matching by identity and time lets the Agent omit a
link when it cannot attribute a lock wait to a sampled execution.

### Idle holders and payload (`DB2W-6`, `DB2W-7`, `DB2W-9`, `DB2W-11`)

For holder handles absent from the raw in-flight rows, a targeted `MON_GET_CONNECTION` read
fetches context for idle connections that were open when the snapshot was taken. A separate
package-cache read resolves the connection's last executable when text is available, including
for customers who enabled activity without query metrics. The package-cache grant is optional
for activity. A holder row can be emitted without its statement text.

Idle holders carry connection identity and context, unit-of-work start time, workload state, last
request type, and available statement fields. In-flight rows carry the following optional fields:

| Source | Fields |
| --- | --- |
| Coordinator | `event_state`, `event_type`, `event_object`, `event_object_name`, `event_elapsed_ns` |
| Lock wait | `lock_name`, `lock_object_type`, `lock_mode_requested`, `lock_wait_elapsed_ns`, `blocking_application_handles` |

Elapsed fields use Db2 timestamps and are expressed in nanoseconds. For `event_object_name`,
the collector emits names for locks, WLM queues, latches, and table queue sends and receives.
It omits free-text event details. Both row types share the activity
obfuscator, the 16 KiB statement-text limit, and extracted SQL metadata, including comments.

The payload keeps oldest-first in-flight rows ahead of idle holders and stops at 20 MB of
serialized data. Links form chains through the emitted handles. They are pruned if their target
does not fit or has gone away.

### Setup and failures (`DB2W-10`, `DB2W-12`, `DB2W-13`)

Waits and blockers require `EXECUTE` on both `MON_GET_AGENT` and `MON_GET_APPL_LOCKWAIT`.
If either grant is missing, the joined query fails and the Agent uses the base activity query.
The warning names both grants and the SQLCODE. Missing grants, routines, or columns trigger a
five-minute cooldown for enrichment. An optional read interrupted with `SQL0952N` waits 30
seconds before retrying. Base query activity continues during the cooldown.
A connection error drops the incomplete snapshot and uses existing DBM health reporting.
Cancellation prevents new database reads.

The queries are read-only and each has a five-second timeout. The normal path uses one statement
plus up to two targeted reads when idle holders need context and SQL text. Debug telemetry
records read errors and row limits, blocked rows, idle rows, normalization drops, and the payload
limit. A readable HADR standby reports local activity.

## Verification

The final code passed the standalone Db2 11.1, 11.5.5.1, and 12.1.5.0 suites, both HADR
takeover and readable-standby suites, and the packaged-Agent activity smoke test on 11.5.5.1.
Database-backed cases cover blocking chains, both missing-grant cases, and a lock waiter
whose coordinator reports a different event. In a Db2 12.1.5.0 probe, three sessions held
the same lock and `MON_GET_APPL_LOCKWAIT` reported one. After that holder committed, the next
activity payload showed the same wait and linked to a different holder. SQL fixture cases
cover several input holder rows, overlapping executions, ambiguous lock names, and both input
caps.

On the small Db2 12.1 lab workload, median read time was 5.34 ms at idle and
8.57 ms with 12 blocked sessions. The previous split reads took 2.80 ms
and 5.29 ms in the same runs.

## Remaining gaps

- Backend decoding, blocking graphs, UI exposure, and the other follow-up work in the SPEC
  are separate milestones. In a mixed-payload test against `dd-go` at `ebd2e78135bc`, existing
  in-flight activity survived while the idle row was skipped. The usage metric counted both
  input rows. This is accepted for free Preview. Revisit row accounting with the backend and
  billing owners before paid availability. [Preview terms](https://docs.datadoghq.com/database_monitoring/setup_db2/selfhosted/)
- Customer-scale contention and cross-member attribution remain unverified. The earlier wire
  capture applies to the split implementation.
