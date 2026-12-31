# IBM Db2 execution plans

**Scope:** Agent collection for single-member Db2 LUW 11.1, 11.5, and 12.1. See [DESIGN.md](DESIGN.md) for implementation and verification.

## Goal

Show the access plan Db2 used for a monitored query, so a user can relate its operators and
estimates to query metrics. This stack lands Agent capture for the January 20 release.
Backend readback and UI rendering follow before the February 1 GA target.

## Collection

- **DB2P-1, DB2P-15 · Opt-in.** Require DBM, query metrics, and `execution_plans.enabled`.
  Plan collection also requires Agent 7.86.0 or later for the fixed Db2 SQL lexer. The flag
  defaults to false. Warn when plans are enabled without query metrics or a supported Agent.
- **DB2P-2, DB2P-3 · Cached sections.** Use `EXPLAIN_FROM_SECTION` on sections whose execution
  count increased since the last metrics snapshot. A section is the compiled statement in
  Db2's package cache. Skip the baseline, SQL tagged `DDIGNORE`, and the check's own explain
  call. The check does not prepare, re-optimize, or run the application SQL.
- **DB2P-5, DB2P-6 · Identity and frequency.** Use the existing DBM query signature and an
  unsigned hexadecimal encoding of Db2's `PLANID`. A successful query/plan pair is suppressed
  for 15 minutes per live collector. A restart or a separate collector can resend it. The
  native ID is used as reported by Db2.
- **DB2P-7, DB2P-14 · Bounded work.** Send query metrics first and prioritize sections by
  elapsed time in the interval. Attempt at most five explains per metrics run, including
  failures. Stop taking work at the interval deadline or on cancellation. Check that budget
  between reads and discard a plan that finishes late. An in-flight call and its cleanup can
  run past the deadline. Discard plans above 1,024 explain rows or 1,000,000 encoded event bytes
  and report the rejection in internal telemetry.

## Plan event

- **DB2P-4, DB2P-8 · Definition.** Use operators, input edges, costs in timerons, per-edge
  estimated rows, object names and catalog counts, allowlisted operator arguments, redacted
  predicates, optimization level, and isolation level. The operator's output estimate is
  `null` unless a single outgoing stream supplies it. Costs and row counts are estimates.
- **DB2P-9, DB2P-18 · Privacy.** Use the already obfuscated query text. Project only allowlisted
  fields and argument types. Use SQL obfuscation on predicate text and omit it when unavailable,
  above 16 KiB, or when redaction fails. The check owns this path. A future Agent plan-obfuscator
  integration requires its own Db2 schema and validation.
- **DB2P-17 · Correlation.** Send a `plan` event on the DBM samples track with the DBM query
  signature and plan signature. The `ibm_db2` block carries `member`, `executable_id`, and
  `planid` in the same format as activity. Downstream retention and activity linking are
  follow-up work.

## Db2 setup and failure behavior

- **DB2P-10, DB2P-11 · Explain tables.** A DBA creates the explain tables and grants
  `EXECUTE` on the section procedure, `INSERT` on the explain tables, and `SELECT` on the
  seven tables the check reads. The check uses a dedicated connection and rolls back each
  explain, including interrupted or failed reads. Temporary writes and locks are part of
  the procedure. Application-table privileges are unnecessary. When `explain_schema` is
  unset, Db2 tries the monitoring user's schema and then `SYSTOOLS`.
- **DB2P-12, DB2P-13 · Recovery.** Warn and retry after five minutes when explain tables or
  permissions are missing or incompatible, or when Db2 rejects the write on an HADR standby.
  Query metrics continue. See [setup](../../README.md#enable-execution-plan-collection).

## Acceptance

- In the Db2 workspace, capture an exercised cached section and verify the graph, query
  signature, predicate redaction, and rollback. Exercise timeout and oversized-result
  recovery. With collection disabled, observe zero plan events.
- Before enabling for GA, trace a sample from the packaged Agent through the backend and
  render its plan next to the matching query in the UI.

## Deferred work

Backend field retention, plan/activity linking, UI, MCP, and plan-specific health events are
outside this Agent stack. Runtime row counts and timings, a fresh explain of SQL text, plans for
evicted sections, raw plan or statement text, plan insights, and multi-member and standby
collection are outside this milestone.
