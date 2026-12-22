# Plan: DBMON-7006, link SQL Server XE query errors and completions to APM traces

Ticket: https://datadoghq.atlassian.net/browse/DBMON-7006

## What the ticket asks

dd-trace-java sends trace and span IDs to SQL Server through `SET CONTEXT_INFO`, not a SQL comment.
The goal is to link XE query errors (for example 1205 deadlock victim, 1222 lock timeout) and
query completions to the APM trace that ran them. The work spans four places:

1. **Agent (this repository):** collect `context_info` from the XE sessions.
2. **Public docs (`DataDog/documentation`):** the XE session DDL shown to customers must add the
   `sqlserver.context_info` action.
3. **dd-go:** decode `context_info` and pass it to `traceextractor.ExtractTraceFromContextInfo`
   in `activityprocessor/sqlserver_events.go` instead of `""`.
4. **dd-source skills:** teach the `dbm-sqlserver` skills and `investigate_sqlserver.md` to query
   `/api/v2/databases/query_errors/search` and pivot to the trace.

## What this repository already has

Item 1 already merged in #25838 and is on this branch:

- `sqlserver/datadog_checks/sqlserver/xe_collection/base.py` keeps `context_info` in
  `BASE_STRING_FIELDS`, so it reaches `query_details` in the payload.
- `sqlserver/tests/test_xe_collection.py` checks it for `rpc_completed` and `error_reported`,
  and checks that it is an empty string when the action is missing.
- Every test XE session DDL (`tests/compose*/setup.sql`, `tests/compose-ha/sql/*.sql`) adds
  `sqlserver.context_info` to every event.
- `sqlserver/CHANGELOG.md` lists the change.

Items 2, 3 and 4 live in other repositories and cannot be done here.

## What is left here

One small gap: the config docs do not tell users that the XE sessions need the
`sqlserver.context_info` action for trace correlation. Users build these sessions by hand from
the public docs, so a session made before #25838 sends an empty `context_info` and nothing
says why. The fix is one sentence in the `query_completions` and `query_errors` descriptions,
under both `collect_xe` and the deprecated `xe_collection`.

Steps:

1. In `sqlserver/assets/configuration/spec.yaml`, add to the four `query_completions` and
   `query_errors` descriptions: "To correlate events with APM traces, add the
   `sqlserver.context_info` action to every event in the XE session."
2. Regenerate the example with `ddev validate config -s sqlserver`. Run
   `ddev validate models -s sqlserver` too; it should change nothing, since only descriptions change.
3. Open the PR (draft), then add `sqlserver/changelog.d/<PR>.fixed`, because
   `conf.yaml.example` ships with the Agent. Text: "Document that XE sessions need the
   `sqlserver.context_info` action to correlate events with APM traces."
4. QA label: ask the user (`sqlserver` is not owned only by `@DataDog/agent-integrations`).
   A docs-only change suggests `qa/skip-qa`.

No new tests: the change is text only, and the collection is already tested.

```parts
- id: xe-ctx-docs
  title: Document the context_info XE action in the SQL Server config spec
  owns:
    - sqlserver/assets/configuration/spec.yaml
    - sqlserver/datadog_checks/sqlserver/data/conf.yaml.example
    - sqlserver/changelog.d/*
```

## Acceptance

- [ ] `spec.yaml` says, for `query_completions` and `query_errors` under both `collect_xe` and
      `xe_collection`, that the session needs `sqlserver.context_info` for APM correlation.
- [ ] `conf.yaml.example` is regenerated from the spec, and `ddev validate config -s sqlserver`
      and `ddev validate models -s sqlserver` pass with no other diff.
- [ ] `ddev test --lint sqlserver` passes.
- [ ] A `sqlserver/changelog.d/<PR>.fixed` entry exists with the real PR number.
- [ ] The PR is a draft, uses the PR template, and has one QA label chosen by the user.
- [ ] The PR description says the Agent collection shipped in #25838, and that the public docs
      DDL, dd-go decoding and dd-source skills remain, tracked in DBMON-7006.

## Out of scope (other repositories)

- `DataDog/documentation`: check that the SQL Server XE session DDL adds
  `sqlserver.context_info`. Not verified here: the docs were not reachable from this machine.
- dd-go: pass the decoded `context_info` to `ExtractTraceFromContextInfo`
  (`sqlserver_events.go:134` and `:326`). This is the change that makes the ticket's acceptance
  criterion (a 1205 or 1222 error linked to its trace) true.
- dd-source: update the `dbm-sqlserver` skills and `investigate_sqlserver.md` once
  dd-source#231901 lands in `code_exec`.
