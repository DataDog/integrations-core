# IBM Db2 execution plans

The check sends opt-in cached-section plans on the DBM samples track after submitting query
metrics. Plan collection requires Agent 7.86.0 or later, which includes the Db2 SQL lexer fix.
An older or unrecognized Agent version leaves plan collection disabled.
The [SPEC](SPEC.md) defines the rollout and event contract.

## Agent verification

| Path | Evidence |
| --- | --- |
| Cached identity | Across Db2 11.1, 11.5.5.1, and 12.1.5.0, the tested literal variants shared a `PLANID`. Adding an index changed the section, `PLANID`, and graph. `db2exfmt` matched captured IDs, operator types, costs, and estimated rows within its output precision. |
| Procedure timeout | With `ibm_db` 3.2.6 on the same three versions, a lock-holder control took about eight seconds. With `QueryTimeout=2`, the procedure returned SQLCODE -952 in 2.9–3.0 seconds. Subsequent explains succeeded and the explain tables stayed empty. |
| Grants and standby | Earlier matrix runs verified documented privileges without application-table access, rollback after a read failure, and continued metrics with zero plans on two HADR standby versions. |
| Emission and redaction | An earlier local receiver test on Db2 11.5.6.0 captured 80 plans each from owner and restricted users. The events matched metrics and had zero canary hits across 4,054 captured request bodies. Disabling plans produced zero plan events. |

[Original Agent evidence](https://github.com/DataDog/integrations-core/blob/965ec4abce242d36fab8ab0bfe6ae1c6ada5595d/ibm_db2/docs/execution-plans/DESIGN.md#agent-verification)

## Remaining gaps

- **Release gate.** Verify packaged Agent emission through deployed backend storage and UI
  rendering. Confirm the backend fields needed for activity linking with the UI owner.
- **Resource limits.** The attempt, deadline, and read limits bound check work. Db2 has already
  generated the explain rows when the reader applies its cap. Collection and rollback still
  share the metrics worker. Overhead on larger customer workloads remains unverified.
- **Identity and scope.** Cross-member and cross-Agent plan identity are unverified. Other
  unmarked monitoring SQL may qualify.
- **Deferred.** An Agent-level Db2 plan obfuscator, MCP, plan-specific health events, and
  multi-member or standby plans need separate work.

## Collection path

1. Reuse the metrics job's package-cache deltas and obfuscated text lookup. Try the highest
   elapsed-time eligible sections first. Use the shared TTL cache to suppress successful
   query-signature and `PLANID` pairs for 15 minutes.
   The check tags its built-in `MON_GET_*` metric queries with `DDIGNORE` to exclude them
   from DBM query metrics and plans.
2. Explain the executable ID and member on a dedicated connection. The reader checks that
   autocommit is off before calling the procedure. It uses the returned key and section number
   to read seven explain tables. The procedure
   temporarily writes and locks explain rows. Roll back in `finally` and close the connection
   if rollback fails.
3. Allow five attempts per run and 1,024 rows across the seven reads for a single plan. Check
   cancellation and the metrics interval deadline before reads and submission. The connection
   sets the procedure timeout. Each table read sets a statement timeout. An in-flight call
   and rollback can extend the job beyond the interval.
4. Project the rows after rollback. Send only allowlisted columns and argument types, redact
   predicates through the existing SQL obfuscator, and omit query comments. Discard events
   above 1,000,000 encoded bytes. The check does one required redaction pass. It uses the same
   output fields on all supported Agents.

The `db.plan.definition` contains plan metadata, operators, and objects. Each operator has
input edges with `stream_count` and either `source_id` or an object name. The operator-level
`stream_count` is its single outgoing estimate when available and `null` otherwise. The
event retains the existing query signature, native plan signature, and Db2 identity block.
[Payload example](https://github.com/DataDog/integrations-core/blob/965ec4abce242d36fab8ab0bfe6ae1c6ada5595d/ibm_db2/docs/execution-plans/DESIGN.md#plan-event-contract)

Setup errors and read-enabled standby stop the plan batch and back off for five minutes.
Canceled Db2 statements, plans above either size limit, and unexpected per-section failures
back off that section for five minutes. Cancellation of the collector and expiration of its
deadline leave the section eligible the next time its counters advance. Setup and failure
telemetry uses Db2 diagnostics and fixed descriptions so connection credentials and raw
predicates stay out of logs.
