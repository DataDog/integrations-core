# Plan: DBMON-7006, link SQL Server XE query errors and completions to APM traces

Ticket: https://datadoghq.atlassian.net/browse/DBMON-7006

## Goal

dd-trace-java sends trace and span IDs to SQL Server through `SET CONTEXT_INFO`, not a SQL
comment. We want XE query errors (for example 1205 deadlock victim, 1222 lock timeout) and query
completions to link to the APM trace that ran them.

The value travels like this: the customer's XE session collects the `sqlserver.context_info`
action, the Agent sends it in `query_details.context_info`, and dd-go decodes it and pulls out
the trace and span IDs. Today the chain breaks at two points: the public docs DDL and dd-go.

## Where each repository stands (checked 2026-12-22, fresh fetch)

| Repository | State |
| --- | --- |
| `integrations-core` (this repo) | **Done** in #25838. `xe_collection/base.py` keeps `context_info`. Tests cover `rpc_completed`, `error_reported` and a missing action. All test XE sessions collect the action. |
| `DataDog/documentation` | **Gap.** `hugo/content/en/database_monitoring/guide/sql_extended_events.md` has 10 events across 4 `CREATE EVENT SESSION` blocks, and none collects `sqlserver.context_info`. Customers copy this DDL, so they never send the value. |
| `dd-go` (`prod`) | **Gap.** `activityprocessor/sqlserver_events.go` passes `""` to `ExtractTraceFromContextInfo` twice. The decoder structs `SQLServerQueryCompletion` and `SQLServerQueryError` in `decoder/payloads.go` have no `ContextInfo` field. |
| `dd-source` (`main`) | **Blocked.** dd-source#231901 (query errors and completions search) is still open. The skill update must wait until it merges. |

Local clones are under `/home/bits/go/src/github.com/DataDog/`. Each part below should run in its
own worktree of the matching clone.

## Parts

Paths in `owns` are relative to the repository named in the title.

```parts
- id: ic-spec-docs
  title: "[integrations-core] Say in the config spec that XE sessions need context_info"
  owns:
    - sqlserver/assets/configuration/spec.yaml
    - sqlserver/datadog_checks/sqlserver/data/conf.yaml.example
    - sqlserver/changelog.d/*
- id: docs-xe-ddl
  title: "[documentation] Add sqlserver.context_info to the public XE session DDL"
  owns:
    - hugo/content/en/database_monitoring/guide/sql_extended_events.md
- id: ddgo-decode
  title: "[dd-go] Decode context_info from XE events and use it for trace extraction"
  owns:
    - database-monitoring/apps/dbm-events-processor/decoder/payloads.go
    - database-monitoring/apps/dbm-events-processor/activityprocessor/sqlserver_events.go
    - database-monitoring/apps/dbm-events-processor/activityprocessor/events_test.go
    - database-monitoring/apps/dbm-events-processor/activityprocessor/resources/sqlserver_query_error_context_info.json
    - database-monitoring/apps/dbm-events-processor/activityprocessor/resources/sqlserver_query_completion_context_info.json
- id: skills-trace
  title: "[dd-source] Teach the dbm-sqlserver skills the error-to-trace workflow"
  owns:
    - domains/database-monitoring/shared/libs/mcp/skills/datadog/dbm-sqlserver/**
    - domains/database-monitoring/apps/apis/dbm-gen-ai/internal/assistant/skill_prompts/investigate_sqlserver.md
  after: ddgo-decode
```

### ic-spec-docs (integrations-core)

A small, optional follow-up. Users build XE sessions by hand, so a session made before #25838
sends an empty `context_info` and nothing says why.

1. In `sqlserver/assets/configuration/spec.yaml`, add one sentence to the `query_completions` and
   `query_errors` descriptions, under both `collect_xe` and the deprecated `xe_collection`:
   "To correlate events with APM traces, add the `sqlserver.context_info` action to every event
   in the XE session."
2. Run `ddev validate config -s sqlserver` to regenerate `conf.yaml.example`, then
   `ddev validate models -s sqlserver` (it should change nothing).
3. Open a draft PR, then add `sqlserver/changelog.d/<PR>.fixed`, because `conf.yaml.example`
   ships with the Agent.
4. Ask the user for the QA label. `sqlserver` is not owned only by `@DataDog/agent-integrations`.
   Since only text changes, `qa/skip-qa` seems right.

### docs-xe-ddl (documentation)

1. Add `sqlserver.context_info` as the last action of every event in the guide: `rpc_completed`,
   `sql_batch_completed`, `module_end`, `error_reported` and `attention`. That covers both the
   `ON SERVER` blocks and the Azure SQL Database `ON DATABASE` blocks, 10 events in all. The
   integrations-core test DDL (`sqlserver/tests/compose/setup.sql`) shows the exact shape.
2. Check that Azure SQL Database accepts the action in a database-scoped session, by querying
   `sys.dm_xe_objects` for `name = 'context_info' AND object_type = 'action'` or by running the
   DDL. If it does not, leave the `ON DATABASE` blocks alone and say so in the PR.
3. Add one short sentence saying the action lets Datadog link events to APM traces from tracers
   that set `CONTEXT_INFO`. Also say that existing sessions must be recreated, or each event
   dropped and added again, because an event's actions cannot be changed in place.
4. Edit only the English page. The `es`, `fr`, `ja` and `ko` copies come from the translation
   pipeline.

### ddgo-decode (dd-go)

1. In `decoder/payloads.go`, add
   `ContextInfo string \`json:"context_info,omitempty"\`` to the `QueryDetails` of both
   `SQLServerQueryCompletion` and `SQLServerQueryError`.
2. In `activityprocessor/sqlserver_events.go`, pass `row.QueryDetails.ContextInfo` instead of
   `""` in `createSQLServerQueryErrorEvent` and `createSQLServerQueryCompletionEvent`. Update the
   two comments that say no context info is available.
3. Do not forward the raw value to the writer events unless a consumer needs it. The trace fields
   are what matter, and the activity path already shows how they are set.
4. Tests in `activityprocessor/events_test.go`: add one error case (number 1205) and one
   completion case, each from a new fixture whose `context_info` is a real dd-trace-java value
   with no SQL comment. Assert that `Trace` has the expected `TraceID`, `SpanID` and `Sampled`.
   Use a value from `resources/sqlserver_apm_dbm_full_mode.json` and its existing expectations,
   so the IDs are known to be correct. Leave the existing fixtures as they are: they cover the
   case where `context_info` is missing.
5. Run the package tests with the repository's usual command (Bazel or `go test ./...` under
   `dbm-events-processor`).

### skills-trace (dd-source)

Start only after dd-source#231901 merges and reaches `code_exec`. It is still open, and nothing
on `main` mentions `query_errors/search` yet.

1. In `dbm-sqlserver/SKILL.md` and `dbm-sqlserver/investigate/SKILL.md` (the two skill copies),
   and in `investigate_sqlserver.md`, describe this workflow: search
   `/api/v2/databases/query_errors/search` for error 1205 or 1222, read `trace_id` and `span_id`
   from the result, and open the APM trace. Do the same for slow queries with
   `query_completions/search`.
2. Say that the IDs are present only when the service is traced with DBM full mode and the XE
   session collects `sqlserver.context_info`.
3. Run the skill lint or eval the repo has for these files, if any.

`after: ddgo-decode` because the skill tells agents to rely on `trace_id` being filled, and
until dd-go ships it is empty for `CONTEXT_INFO` tracers.

## Acceptance

- [ ] `integrations-core`: the spec says the XE session needs `sqlserver.context_info` for APM
      correlation. `conf.yaml.example` is regenerated, `ddev validate config/models -s sqlserver`
      and `ddev test --lint sqlserver` pass, and a `.fixed` changelog entry exists.
- [ ] `documentation`: every event in the guide's XE session DDL collects `sqlserver.context_info`,
      or the PR explains why the Azure `ON DATABASE` blocks don't. The page tells users to
      recreate existing sessions.
- [ ] `dd-go`: both decoder structs read `context_info`, and both SQL Server XE event paths pass
      it to `ExtractTraceFromContextInfo`. New tests show a 1205 error and a completion, each
      carrying only `context_info`, coming out with the right trace ID, span ID and sampled flag.
      The existing tests still pass.
- [ ] `dd-source` (after #231901 merges): both `dbm-sqlserver` skill copies and
      `investigate_sqlserver.md` document going from an error in `query_errors/search` to its
      APM trace.
- [ ] End to end (the ticket's own criterion), checked on staging after dd-go deploys: a 1205 or
      1222 error raised by an instrumented Java service links to its APM trace, and its
      `trace_id`/`span_id` show up in `query_errors/search`.
- [ ] Every PR is a draft, follows its repository's template, and links DBMON-7006.
