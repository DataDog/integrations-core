# Dogbase integration agent notes

This supplements the repository's root `AGENTS.md` — read that first for general conventions (naming, testing, changelogs, PRs); it still applies here.

## Architecture and ClickHouse wire protocol compatibility

Dogbase speaks SQL and the ClickHouse HTTP wire protocol (`clickhouse-connect`), while running Datadog's custom storage and query execution engines (Apache Arrow, Apache Parquet, Distributed DataFusion, Tantivy, and SES). Because Dogbase does not necessarily expose every ClickHouse-specific `system.*` table (for example MergeTree `system.parts`, `system.merges`, `system.mutations`, or `system.replication_queue`), `DogbaseCheck`:

- Discovers available `system.*` tables via `system.tables` on connect and skips metric queries whose backing system table is absent.
- Gracefully degrades in DBM async jobs when optional ClickHouse-style system tables are unavailable, logging once rather than failing check cycles.
- Supports both standard `username`/`password` auth and `access_token` / `custom_headers` auth for managed Dogbase endpoints.
- Allows overriding `query_log_table` and `processes_table` if a Dogbase deployment exposes query history or active sessions under non-default table names.
- Reports connectivity via the `dogbase.can_connect` gauge metric (no service checks, per repository rules for new integrations).

## Bulk match queries live in JSON

The `SystemEvents`, `SystemMetrics`, and `SystemAsynchronousMetrics` advanced queries ship as compact JSON lookup tables under `datadog_checks/dogbase/data/system_*.json` and are loaded by `datadog_checks/dogbase/advanced_queries/__init__.py`.
