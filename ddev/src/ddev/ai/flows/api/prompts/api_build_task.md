---
type: prompt
name: api_build_task
---
Implement the validated API collection for **${integration}**, complete its configuration, and
reconcile the whole build.

## PRD

${prd}

## Design handoff

${api_design_memory}

Read the design handoff and the current target before editing. Run `ddev_create` first, as your
standing builder contract describes, and use the design handoff's metric namespace. Existing files
are not necessarily scaffold examples.

## Implementation

Implement the focused custom client, check orchestration, metric submissions, metadata.csv, and any
designed API-log collection according to your standing builder contract. Replace remaining scaffold examples.
Declare each product option the code reads in spec.yaml, then run ddev_validate config and models
with sync=true so `self.config.<option>` is typed.

## Direct API log collection

When the design includes remote API logs, implement them as logs, not events. Guard all expensive
list/export/poll/download work with `self.logs_enabled`. Normalize each record into a safe send_log
payload with a string message, seconds-since-epoch timestamp when available, stable source/service
and tags, and only approved structured fields. Remove secrets and sensitive raw content identified
by the design.

Use `get_log_cursor(stream)` and `send_log(data, cursor=next_cursor, stream=stream)` as the durable
delivery boundary. Choose deterministic stream names from stable vendor identities; do not use
mutable display names, timestamps, raw URLs, or secrets. The cursor must contain every field needed
to resume without gaps, including timestamp tie-breaker, page/file/job identity, and record offset
where applicable. send_log already persists `log_cursor_<stream>` after submission, so never write
a duplicate manual watermark for the same position.

Normalize or hash stream identity into a bounded cache-key-safe value. Never include credentials,
query strings, path separators, mutable labels, or unbounded arbitrary response text. Ensure a
record-level cursor can resume within a multi-record page; a next-page token alone is not a valid
cursor until the entire current page is committed.

Advance a cursor only through the last contiguous successfully parsed and submitted record. For an
archive or export, mark the artifact complete only on its final record. A page, poll, download,
parse, or submission failure must leave later work uncommitted so restart favors bounded duplicates
over loss. Manual persistent cache may hold distinct recoverable job-discovery state only when the
design requires it; it must be reconstructible and must never outrun the log cursor.

Apply the design's explicit poison-record policy for permanently invalid records. Transient fetch,
download, and parse failures retain the prior cursor. A non-retriable record may advance only when
the validated policy records a safe identifier and intentional drop; never silently skip it.

Bound polling attempts/deadlines, backfill windows, pages, files, records, and state size with
code constants. A work-budget boundary preserves the next unprocessed position, even within an
artifact; later runs and restarts must deliver the remainder before marking it complete. A warning
does not justify truncating the source at that budget. Handle documented terminal export states
and expiration. Do not sleep forever in a check. Preserve the
design's first-run and cache-corruption policy and its honest at-least-once/restart guarantees.
Use LogCrawlerCheck/LogStream only when the design selected it; a combined metrics-and-logs check
may keep AgentCheck and use a focused log collector instead.

## Configuration and manifest

Complete the spec and generated artifacts under the standing configuration contract. Reconcile
all config reads with product fields or shared templates, remove unused options, and preserve the
design's defaults and bounds unless current code or vendor evidence justifies a correction.

Include init_config/default and init_config/http under init_config, and instances/default and
instances/http under instances. Reuse template overrides for authentication, headers, TLS, proxies,
timeouts, tags, and collection interval. Compare a couple of existing API specs for the applicable
conventions. Give each product option a non-secret example, description, and appropriate
fleet_configurable value.

Use spec value constraints supported by `OPENAPI_SCHEMA_PROPERTIES` in
`datadog_checks_dev/datadog_checks/dev/tooling/configuration/constants.py`. Constrain values only as
far as the vendor contract requires; a base URL may include a reverse-proxy path prefix. For custom
validators, inspect the generated hooks: `instance_<option>` sees explicitly supplied raw values,
`check_instance` sees the final model with defaults, and `initialize_instance` sees raw input without
defaults. Custom validation raises ValueError and returns the hook's input.

For direct send_log ingestion, add a logs template example with `type: integration`, source, and
any justified service/default-service setting. Local file/journald collection needs its separate
stanza. Order file entries to match prepared `DD_LOG_<N>` mounts, with concrete source and service.
Use the vendor-documented standard file path and describe it as install-dependent; inspect the lab
only to confirm file name and line format, since it may run as a non-standard user. The global
Agent `logs_enabled` flag is not a custom instance option.

Complete manifest.json: remove instructional placeholders, reconcile the display name, integration
identity, metric namespace, check metric, and declared telemetry with the implementation, and verify
referenced local assets exist. Use applicable manifest guidance for required fields and classifiers;
report unresolved identity or asset requirements rather than inventing values. Later phases do not
author the manifest. Repair production-code inconsistencies revealed by this reconciliation or the
build reviewer within the build phase's ownership.

Regenerate and verify artifacts with these tools:

1. ddev_validate config with sync=true;
2. ddev_validate models with sync=true;
3. ddev_validate metadata;
4. ddev_lint with fmt=true;
5. ddev_lint without formatting.

Fix scoped issues and regenerate after subsequent spec changes.

Finish with a concise reviewer summary: changed paths, exact command outcomes, design departures,
log delivery/resumption behavior and required configuration, and incomplete requirements. Name
unsupported requirements and unresolved problems. Point to code and metadata for mappings and
catalogs instead of repeating them. Distinguish passing, failed, and unrun commands; do not claim
generation, validation, or tests that did not run.
