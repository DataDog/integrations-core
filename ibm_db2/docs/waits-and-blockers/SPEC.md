# IBM Db2 waits and blockers: SPEC

**Maturity:** Database Monitoring for Db2 Preview.
**Design:** [DESIGN.md](DESIGN.md).

## Purpose and scope

Db2 query activity shows which statements are running, but not what they are waiting for or
who is blocking them. A statement stuck behind another application's lock looks the same as a
statement doing work. The existing lock-wait counters in query metrics show that waits happened,
not who caused them.

This milestone adds wait state and blocker identities to the activity snapshots the Db2 Check
already sends. The scope is the Agent integration. Backend processing and product surfaces are
later milestones.

## Terminology

- **Activity row:** one in-flight statement in a query activity snapshot (`ibm_db2_activity`).
- **Application handle:** Db2's identifier for one connection. Activity rows already carry it
  as `application_handle`.
- **Coordinator agent:** the Db2 agent that works on behalf of one application. Its current
  *event* (for example "acquire lock" or "wait in a WLM queue") is Db2's equivalent of a wait
  event.
- **Lock wait:** an application waiting to acquire a lock that one or more other applications
  hold. The waiting application is the *requester*; each application holding the lock is a
  *holder*, also called a *blocker*.
- **Idle blocker:** a holder with no in-flight statement, for example an application that
  updated a row and is now waiting for its client inside an open unit of work.
- **Unit of work:** a Db2 transaction.

## Decisions

- **`DB2W-1` Part of query activity.** The check collects waits and blockers whenever it collects
  query activity (`dbm: true` and `query_activity.enabled: true`), on the same cadence. There is
  no separate option, as for SQL Server and Postgres activity.
- **`DB2W-2` Wait state.** Each activity row carries what the statement's coordinator agent is
  doing: its event state, event type, and event object, the object's name when Db2 provides one,
  and how long the agent has been in that state. Examples:
  - Waiting for a lock: `ACQUIRE` / `LOCK`, with the lock name.
  - Queued by a workload management threshold: `WAIT` / `WLM_QUEUE`, with the threshold name.
  - Doing work: `PROCESS` / `REQUEST`.

  Coordinator state and lock waits are independent observations. The lock-wait data determines
  who is waiting and who holds the lock (`DB2W-3`, `DB2W-8`).
- **`DB2W-3` Lock waits.** A row that waits for a lock also carries the lock name, the lock's
  object type, the mode it requested, and how long it has waited.
- **`DB2W-4` Blockers.** A row that waits for a lock lists the holder handles that
  `MON_GET_APPL_LOCKWAIT` reports and whose rows are emitted in the same snapshot. Db2 can report
  just one holder when several sessions hold the lock. A later sample of the same wait can report
  a different holder after the first one releases its lock. A holder that Db2 cannot identify
  (handle `0` or unknown, for example after a crash or on another member) is not listed. If no
  holder row is emitted, the list is empty. Rows that do not wait for a lock have no list.
- **`DB2W-5` One identity namespace.** Blocker handles refer to the `application_handle` of other
  rows in the same snapshot, or of idle-blocker rows (`DB2W-6`).
- **`DB2W-6` Idle blockers.** A holder named in `DB2W-4` that has no in-flight statement appears as
  its own row, as in SQL Server activity. The row carries:
  - The connection's identity and context, as activity rows do.
  - When its unit of work started, its workload occurrence state (for example `UOWWAIT`, waiting
    for its client), and its last request type (for example `EXECUTE` or `FETCH`).
  - Its most recent statement, obfuscated, when Db2 still has it in the package cache. The most
    recent statement is not necessarily the one that took the lock.

  Only holders named by a lock wait in the same snapshot are added.
- **`DB2W-7` Chains, not trees.** A blocker that is itself waiting lists its own blockers, so a
  chain appears as a sequence of rows. A row that blocks others and lists no blockers is a root
  of the chain visible in the snapshot. Its own blockers may be missing from the snapshot.
  The Agent does not compute trees or roots.
- **`DB2W-8` Same snapshot.** Emit lock details and links only when a single lock wait can be
  attributed to one sampled execution. Use the requester's member, application handle, statement
  identity, and the wait start time. Omit lock details and links if the match is ambiguous or
  either the activity or lock-wait read is truncated.
- **`DB2W-9` Privacy.** Idle-blocker rows can carry the obfuscated most recent statement described
  in `DB2W-6` and its standard activity metadata, including extracted SQL comments. Statement
  text follows the activity rules (obfuscated, 16 KiB limit). Lock names, threshold names, and latch
  names are Db2 identifiers, not data values, and are sent as Db2 reports them. Db2's free-text
  event details are not sent.
- **`DB2W-10` Compatibility.** Waits and blockers need `EXECUTE` on both routines,
  named `SYSPROC.MON_GET_AGENT` and `SYSPROC.MON_GET_APPL_LOCKWAIT`. If either grant is missing,
  waits and blockers are disabled and base query activity continues. The Agent logs the SQLCODE and
  the grants to apply. It retries enrichment on the next collection after five minutes, without
  emitting a DBM health event for the missing grant.
- **`DB2W-11` Limits.** The check uses at most 1,000 lock-wait rows per snapshot. Idle-blocker rows
  follow the in-flight rows, which keep their existing oldest-first order and 1,000-row limit,
  and all rows share the existing 20 MB snapshot limit. When the snapshot is full, idle-blocker
  rows are the first dropped, as in SQL Server activity.
- **`DB2W-12` Read-only.** The check only reads monitoring functions. It needs no event monitor
  and no change to Db2 monitoring configuration; Db2 always maintains lock-wait state.
- **`DB2W-13` Versions and topologies.** Supported on the versions the check tests today: Db2 LUW
  11.1, 11.5, and 12.1, single-member databases. This matches the existing Preview scope.
  In HADR deployments, each monitored server reports its local activity, including readable
  standbys.

## Non-goals and deferred work

- **Later milestones:** backend processing, blocking views, MCP support, and new wait-and-blocker
  health event types.
- Lock-wait, lock-timeout, and deadlock history through event monitors, and deadlock graphs (the
  analog of SQL Server's `collect_deadlocks`).
- Decoding lock names into table names (`MON_FORMAT_LOCK_NAME`), and per-holder lock modes.
- Lock-count or wait-time metrics, and wait breakdowns from time-spent monitor elements.
- Wait state for statements beyond the activity row limit.
- Holders on other members (pureScale and DPF), Db2 for z/OS, and Db2 for i.
