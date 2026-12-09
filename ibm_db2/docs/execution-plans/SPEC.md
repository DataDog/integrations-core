# IBM Db2 execution plans: SPEC

**Status:** proposed. Nothing in this milestone is implemented yet.
**Maturity:** customer-facing Preview (Database Monitoring for Db2 is in Preview). This milestone
is the initial, minimal implementation.
**Design:** [DESIGN.md](DESIGN.md).

## Purpose and scope

Db2 DBM users can see which queries are expensive (query metrics) and what is running now
(query activity), but not why a query is expensive. Execution plans answer that question.

This milestone makes the `ibm_db2` check sample the access plans of statements that ran and send
them as plan events. It changes only the integration in `integrations-core`. It adds no DBM
health events and needs no backend, UI, or Agent change. Users cannot see Db2 plans in the DBM
UI after this milestone; later milestones add that.

## Terminology

- **Package cache:** Db2's in-memory cache of compiled statements. Query metrics already read it
  through `MON_GET_PKG_CACHE_STMT`.
- **Section:** the compiled, executable form of one statement in the package cache. Its access
  plan is fixed for the section's lifetime.
- **Executable ID:** Db2's identifier for one section. It changes each time a statement is
  compiled into the cache again.
- **Plan ID:** Db2's `PLANID` monitor element, a hash that identifies an access plan.
- **Section explain:** Db2's `EXPLAIN_FROM_SECTION` procedure. It writes the plan of an existing
  section into the explain tables without compiling or running the statement.
- **Explain tables:** Db2 tables (`EXPLAIN_INSTANCE`, `EXPLAIN_OPERATOR`, and others) that hold
  explain output. A DBA creates them.
- **Agent plan obfuscator:** the Agent's `obfuscate_sql_exec_plan` function, which Postgres and
  MySQL plans pass through. It keeps the values of the plan fields it knows and replaces all
  other values with `?`.

## Decisions

- **`DB2P-1` Opt-in.** The check collects plans only when `dbm: true`, query metrics are enabled,
  and `execution_plans.enabled: true`. The default is `false`. If plans are enabled while query
  metrics are disabled, the check logs a warning and collects no plans.
- **`DB2P-2` The plan Db2 used.** Each plan describes a section that is in the package cache.
  The Agent never re-optimizes, prepares, or runs the query text, and never changes the package
  cache. Example: two executions of `SELECT * FROM ORDERS WHERE ID = ?` that share a section
  produce the same plan, even if statistics changed since the section was compiled.
- **`DB2P-3` Which statements.** A statement is eligible when its execution count increased
  during a query metrics collection. Statements that the Agent issues itself (`/* DDIGNORE */`)
  are never explained. The first collection after a start only records a baseline, so it
  produces no plans.
- **`DB2P-4` Estimates only.** Plans show the optimizer's estimates: cumulative total cost and
  first-row cost in timerons, and estimated row counts. Plans do not show actual per-operator
  row counts or times.
- **`DB2P-5` Plan identity.** Each plan carries the same query signature as the query's metrics,
  full query text, and activity samples. Its plan signature is derived from Db2's `PLANID`. The
  same plan has the same signature across sections, members, restarts, and Agents. A changed
  access plan has a different signature.
- **`DB2P-6` Frequency.** For each database instance, the Agent sends each pair of query
  signature and plan signature at most once every 15 minutes. This matches SQL Server (4 plans
  per hour per query) and Oracle (15-minute plan cache retention). It is not configurable in
  this implementation.
- **`DB2P-7` Bounded time.** Plan collection never delays query metrics: the Agent sends the
  metrics first. Plan collection stops once one query metrics collection interval has passed
  since that collection started, as SQL Server does. The Agent explains the statements with the
  most elapsed time in the interval first. Statements it skips are eligible again later.
- **`DB2P-8` Plan content.** A plan contains:
  - Its operators (for example `TBSCAN`, `IXSCAN`, `FETCH`, `HSJOIN`) and how they connect.
  - For each operator: cumulative total cost, first-row cost, and estimated output rows.
  - The tables and indexes each operator reads, with their catalog row counts.
  - Operator properties from a fixed allowlist, such as join input, scan direction, prefetch,
    lock intent, and sort keys.
  - Predicates, with their literal values obfuscated.
  - The optimization level and isolation level of the section.

  The statement text sent with a plan is the same obfuscated text that query metrics send.
- **`DB2P-9` Privacy.** No literal, parameter-marker, or host-variable value leaves the Agent:
  - The check obfuscates every predicate before sending it. If a predicate cannot be obfuscated,
    or is longer than 16 KiB, the plan omits that predicate's text.
  - The check never sends operator properties that can hold SQL, XPath, or environment text,
    such as remote query text (`RMTQTXT`) or `XPATH`.
  - The check never sends unobfuscated plans.
- **`DB2P-10` No persistent footprint.** The Agent never creates, alters, or drops database
  objects. It leaves no rows in the explain tables after a collection, including when a
  collection fails partway.
- **`DB2P-11` Setup.** A DBA enables plans once per database:
  - Creates the explain tables with `SYSPROC.SYSINSTALLOBJECTS`.
  - Grants the monitoring user `EXECUTE` on `SYSPROC.EXPLAIN_FROM_SECTION`.
  - Grants the monitoring user `INSERT` and `SELECT` on the explain tables.

  `execution_plans.explain_schema` names the schema of the explain tables. When it is unset, Db2
  uses its own rule: the monitoring user's schema, then `SYSTOOLS`. The monitoring user needs no
  privileges on application tables.
- **`DB2P-12` Misconfiguration.** If the explain tables or a privilege are missing, query metrics
  keep working. The Agent logs a warning with Db2's SQLCODE and the object or privilege involved.
  It retries plan collection every 5 minutes and does not repeat the warning in between. It
  sends no DBM health event.
- **`DB2P-13` HADR standby.** Plans are collected from primary databases. A read-enabled HADR
  standby cannot write to explain tables, so the check collects no plans there and logs this as
  in `DB2P-12`. This is temporary; a later milestone can explain standby sections from the
  primary.
- **`DB2P-14` Large plans.** The Agent does not send a plan whose encoded event is larger than
  1 MB, the limit SQL Server uses for its XE plans. It counts such plans in its internal
  telemetry.
- **`DB2P-15` Versions and topologies.** Plans are supported on the versions the check tests
  today: Db2 LUW 11.1, 11.5, and 12.1, single-member databases. This matches the existing
  Preview scope.
- **`DB2P-16` Withdrawn.** Cost and duration fields per plan event. Nothing consumes them without
  backend or UI work.
- **`DB2P-17` Native identifiers.** Each plan event carries the Db2 member, executable ID, and
  plan ID in an `ibm_db2` block, as SQL Server and Oracle plan events carry an engine block. The
  block uses the names and formats of activity rows. Nothing reads it in this milestone; today's
  backend does not store it.
- **`DB2P-18` Obfuscator update is non-blocking.** The Agent plan obfuscator does not know Db2's
  plan fields yet. Adding them is a separate Agent change. Until an Agent has it, the check
  obfuscates plans by itself (`DB2P-9`). On an Agent that has it, the check also passes each plan
  through the Agent plan obfuscator, as Postgres and MySQL do. The plan format is the same in
  both cases, so this release does not wait for the Agent change.

## Assumptions

- `PLANID` does not depend on literal values, and changes when the access plan changes. This is
  verified on real Db2 before release (see [DESIGN.md](DESIGN.md#agent-verification)).
- A rollback removes every row that `EXPLAIN_FROM_SECTION` inserted.
- `EXPLAIN_FROM_SECTION` does not compile statements and adds little load compared to the query
  metrics read.
- Customers enrolled in the Db2 Preview can create explain tables in a database they monitor.

## Non-goals and deferred work

- **Later milestones:** the UI plan view, backend processing of Db2 plans (including storing the
  `ibm_db2` block and linking activity samples to plans), MCP support, and DBM health events for
  plan collection.
- **Separate changes:** the Agent plan obfuscator update and go-sqllexer fixes (`DB2P-18`).
- Actual (runtime) row counts and times per operator. Db2 provides these only through an
  activity event monitor with section actuals (`EXPLAIN_FROM_ACTIVITY`).
- Plans for sections that left the package cache before the Agent explained them.
- Explaining query text with `EXPLAIN PLAN FOR`, or with `CURRENT EXPLAIN MODE`.
- Raw (unobfuscated) plan events, including `collect_raw_query_statement`.
- Db2's optimized statement text and `db2exfmt` text output.
- Plans triggered by query activity samples.
- Configurable plan frequency and time budget.
- Plan insights and index recommendations.
- HADR standby plans, pureScale and DPF multi-member databases, Db2 for z/OS, and Db2 for i.
