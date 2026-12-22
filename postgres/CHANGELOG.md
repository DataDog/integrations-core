# CHANGELOG - postgres

<!-- towncrier release notes start -->

## 23.15.3 / 2026-12-22

***Fixed***:

* Pre-aggregate columns, indexes, and foreign keys per table in Postgres schema collection to eliminate Cartesian row multiplication and reduce temp-file spills. ([#25655](https://github.com/DataDog/integrations-core/pull/25655))
* Join `pg_database` by OID and pass `pd.oid` to `pg_database_size` in instance metrics. ([#26339](https://github.com/DataDog/integrations-core/pull/26339))
* Filter template databases via `datistemplate` across Postgres collectors and remove `template0` and `template1` from default exclude and ignore lists. ([#26340](https://github.com/DataDog/integrations-core/pull/26340))

## 23.15.2 / 2026-12-07

***Fixed***:

* Remove `semver` dependency by reading the `server_version_num` GUC directly. ([#26278](https://github.com/DataDog/integrations-core/pull/26278))

## 23.15.1 / 2026-11-25

***Fixed***:

* Fix the Postgres query metrics text lookup appearing under several query signatures that differ only in `int2`, `int4` or `int8` array casts. ([#26116](https://github.com/DataDog/integrations-core/pull/26116))
* Fix the subscription error metrics on PostgreSQL 19, where `pg_stat_subscription_stats.sync_error_count` was renamed. ([#26144](https://github.com/DataDog/integrations-core/pull/26144))
* Back off query text fetches from `pg_stat_statements` while they keep failing, instead of repeating a full read of the stored query text every collection. ([#26152](https://github.com/DataDog/integrations-core/pull/26152))

## 23.15.0 / 2026-10-29 / Agent 7.86.0

***Added***:

* Add collection of database roles, role memberships and settings, and object privileges, enabled with `collect_roles.enabled`. ([#25279](https://github.com/DataDog/integrations-core/pull/25279))
* Update dependencies ([#25599](https://github.com/DataDog/integrations-core/pull/25599))

***Fixed***:

* Constrain the `port` option to the valid range 1-65535. ([#25475](https://github.com/DataDog/integrations-core/pull/25475))
* Fix per-database dynamic queries continuing to query dropped databases and skipping new ones when `database_autodiscovery` is enabled. ([#25624](https://github.com/DataDog/integrations-core/pull/25624))
* Reconnect when the main database connection is left with a command in progress, which caused every subsequent query to fail with `another command is already in progress`. ([#25644](https://github.com/DataDog/integrations-core/pull/25644))

## 23.14.0 / 2026-10-27 / Agent 7.85.0

***Security***:

* Update boto3 to 1.43.119, which drops the Sectigo root that anchors the compromised eMudhra intermediates. ([#25797](https://github.com/DataDog/integrations-core/pull/25797))

## 23.13.1 / 2026-10-21

***Fixed***:

* Qualify extension names with their schema when warming Postgres extensions. ([#25618](https://github.com/DataDog/integrations-core/pull/25618))

## 23.13.0 / 2026-10-01

***Added***:

* Update dependencies ([#25284](https://github.com/DataDog/integrations-core/pull/25284))

***Fixed***:

* Fix a bug where schemas were collected more often than ``collect_schemas.collection_interval`` when another metadata collection interval was configured lower. ([#25121](https://github.com/DataDog/integrations-core/pull/25121))
* Fix Postgres query metrics dropping statements when plan time statistics decrease. ([#25210](https://github.com/DataDog/integrations-core/pull/25210))

## 23.12.1 / 2026-10-20

***Fixed***:

* Qualify Postgres extension warming with schema ([#25618](https://github.com/DataDog/integrations-core/pull/25618))

## 23.12.0 / 2026-09-02 / Agent 7.84.0

***Security***:

* Send the explain PREPARE for a parameterized query over the extended query protocol, so the server rejects sampled text holding more than one statement. ([#24839](https://github.com/DataDog/integrations-core/pull/24839))

***Added***:

* Update dependencies ([#24817](https://github.com/DataDog/integrations-core/pull/24817))
* Add an `aurora_role` tag with writer and reader values to PostgreSQL metrics emitted from Aurora instances. ([#24901](https://github.com/DataDog/integrations-core/pull/24901))
* Clarify Postgres spec usage of ignore_databases ([#24922](https://github.com/DataDog/integrations-core/pull/24922))

***Fixed***:

* Manage async job lifecycles through the ``DatabaseCheck`` job registry. ([#24824](https://github.com/DataDog/integrations-core/pull/24824))
* Only tear the check down once when it is cancelled, and keep logging usable through the end of teardown. ([#24852](https://github.com/DataDog/integrations-core/pull/24852))
* Remove the logging adapter cleanup from check teardown, which the base class no longer needs. ([#24914](https://github.com/DataDog/integrations-core/pull/24914))
* Respect dbstrict in schema collection ([#24923](https://github.com/DataDog/integrations-core/pull/24923))
* Inherit the check cancellation lifecycle from ``DatabaseCheck``. ([#24933](https://github.com/DataDog/integrations-core/pull/24933))
* Fix Data Observability scheduling so queries with the same monitor ID execute independently. ([#25000](https://github.com/DataDog/integrations-core/pull/25000))
* Move incremental query metrics collection onto the shared query metrics primitives, so cache entries for statements that have left ``pg_stat_statements`` are dropped on every collection instead of only those that reported metrics. ([#25005](https://github.com/DataDog/integrations-core/pull/25005))
* Use a shared ``DDIGNORE_COMMENT`` constant for queries excluded from query metrics. ([#25018](https://github.com/DataDog/integrations-core/pull/25018))
* Use a shared ``INSUFFICIENT_PRIVILEGE`` constant for the query text Postgres returns when a statement is not visible. ([#25019](https://github.com/DataDog/integrations-core/pull/25019))
* Cache the Agent version instead of resolving it for every payload. ([#25021](https://github.com/DataDog/integrations-core/pull/25021))
* Build and cache relation queries once instead of rebuilding them for each database on every check run. ([#25052](https://github.com/DataDog/integrations-core/pull/25052))
* Collect per-database autodiscovery metrics in a single pass over the discovered databases to reduce connection pool churn. ([#25061](https://github.com/DataDog/integrations-core/pull/25061))

## 23.11.0 / 2026-08-05 / Agent 7.83.0

***Security***:

* Expand the set of configuration fields protected behind integration security settings. ([#24646](https://github.com/DataDog/integrations-core/pull/24646))

***Added***:

* Update dependencies ([#24321](https://github.com/DataDog/integrations-core/pull/24321))
* Include logical_database with pg_extension payload_row ([#24709](https://github.com/DataDog/integrations-core/pull/24709))

***Fixed***:

* Cache parameterized-query explain failures caused by ambiguous function calls so they aren't re-attempted on every collection. ([#24505](https://github.com/DataDog/integrations-core/pull/24505))
* Standardize how the integration declares its Database Monitoring platform identifier, and bump the minimum ``datadog-checks-base`` version to 37.42.0. ([#24649](https://github.com/DataDog/integrations-core/pull/24649))

## 23.10.0 / 2026-07-08 / Agent 7.82.0

***Added***:

* Run `diagnose` on check initialization, then emit any warnings and failures as Agent Health events. ([#23645](https://github.com/DataDog/integrations-core/pull/23645))
* Bump the minimum supported version of `datadog-checks-base` to 37.41.0. ([#24267](https://github.com/DataDog/integrations-core/pull/24267))

***Fixed***:

* Update the relations config comment to reflect the current number of metrics generated per relation. ([#24096](https://github.com/DataDog/integrations-core/pull/24096))
* Cache parameterized-query explain failures caused by unresolvable parameter types so they aren't re-attempted on every collection. ([#24102](https://github.com/DataDog/integrations-core/pull/24102))
* Migrate the Postgres check's tag handling to the shared `TagManager`. ([#24265](https://github.com/DataDog/integrations-core/pull/24265))
* Remove duplicated `agent_hostname` logic now provided by the `DatabaseCheck` base class. ([#24270](https://github.com/DataDog/integrations-core/pull/24270))
* Remove duplicated `database_identifier` logic now provided by the DatabaseCheck base class. ([#24278](https://github.com/DataDog/integrations-core/pull/24278))
* Change display priority of Postgres and MySQL to keep only the most important fields on top. ([#24287](https://github.com/DataDog/integrations-core/pull/24287))

## 23.9.1 / 2026-06-16 / Agent 7.81.0

***Fixed***:

* Move cursor yield for Postgres schemas outside transaction. This should avoid creating a broken pool connection on timeout ([#24051](https://github.com/DataDog/integrations-core/pull/24051))
* Cache ignored ``/* DDIGNORE */`` queries in incremental query metrics collector to avoid repeated lookups. ([#24056](https://github.com/DataDog/integrations-core/pull/24056))

## 23.9.0 / 2026-06-09

***Added***:

* Support cron `schedule` field for Data Observability queries. ([#23529](https://github.com/DataDog/integrations-core/pull/23529))
* Add V2 statement metrics collection pipeline with change detection and cached obfuscation, reducing collection latency and memory allocations on the Python and Go runtimes. ([#23823](https://github.com/DataDog/integrations-core/pull/23823))
* Collect ``relkind`` for Postgres tables in DBM schema metadata. ([#23888](https://github.com/DataDog/integrations-core/pull/23888))
* Honor the per-query ``query_timeout`` for Data Observability queries. ([#23896](https://github.com/DataDog/integrations-core/pull/23896))

***Fixed***:

* Set dbms=postgresql in obfuscation options to align query_signature with dbm-logs-processor. ([#23926](https://github.com/DataDog/integrations-core/pull/23926))
* Bump `datadog-checks-base` to `>=37.39.1`. ([#23950](https://github.com/DataDog/integrations-core/pull/23950))
* Make statement_timeout local for Postgres schemas collection ([#23954](https://github.com/DataDog/integrations-core/pull/23954))

## 23.8.1 / 2026-05-20 / Agent 7.80.0

***Fixed***:

* Fix a crash caused by cancel closing database connections while the check is still running. ([#23728](https://github.com/DataDog/integrations-core/pull/23728))

## 23.8.0 / 2026-05-14

***Added***:

* Add Data Observability async job for executing monitoring queries delivered via Remote Configuration. ([#23123](https://github.com/DataDog/integrations-core/pull/23123))
* Add column statistics collection from pg_stats for Database Monitoring. ([#23364](https://github.com/DataDog/integrations-core/pull/23364))
* Surface common Postgres and DBM setup issues through `datadog-agent diagnose`: connection/auth, Postgres version, server GUCs (`shared_preload_libraries`, `track_activity_query_size`, `track_io_timing`, `pg_stat_statements.max`), `pg_monitor` role, `pg_stat_activity` visibility, and per-database `datadog` schema, `pg_stat_statements`, and `datadog.explain_statement` checks. Probes are gated on the subfeature that consumes each dependency and cascade-suppressed so a single root cause yields one actionable row. The statement collector also now distinguishes `pg_stat_statements_not_loaded` from `pg_stat_statements_not_created` so `agent status` points at the right fix. ([#23433](https://github.com/DataDog/integrations-core/pull/23433))
* Add Azure Workload Identity authentication support. ([#23436](https://github.com/DataDog/integrations-core/pull/23436))
* Enable schema collection for Postgres by default. This functionality still requires `dbm:true` or `data_observability.enabled:true`. To disable, set `collect_schemas.enabled: false`. ([#23626](https://github.com/DataDog/integrations-core/pull/23626))

***Fixed***:

* Re-order configuration fields based on real-world usage data. ([#23273](https://github.com/DataDog/integrations-core/pull/23273))
* Fix database name handling in schema collection query construction. ([#23389](https://github.com/DataDog/integrations-core/pull/23389))
* Fix explain statement query construction when statement text contains dollar-quote delimiters. ([#23392](https://github.com/DataDog/integrations-core/pull/23392))
* Fix connection leak and improve error handling during Postgres database connectivity diagnostics. ([#23602](https://github.com/DataDog/integrations-core/pull/23602))
* Qualify the diagnose category with the instance host so multiple instances are distinguishable in `datadog-agent diagnose` output. ([#23620](https://github.com/DataDog/integrations-core/pull/23620))
* Cleanup config field descriptions for Azure Cloud authentication mechanisms. ([#23625](https://github.com/DataDog/integrations-core/pull/23625))
* Close dangling connections and break reference cycles on check cancel to reduce memory retention when checks are restarted or rescheduled. ([#23640](https://github.com/DataDog/integrations-core/pull/23640))
* Eliminate reference cycle in diagnostic instrumentation. ([#23647](https://github.com/DataDog/integrations-core/pull/23647))

## 23.7.0 / 2026-04-15 / Agent 7.79.0

***Added***:

* Update dependencies ([#22996](https://github.com/DataDog/integrations-core/pull/22996))
* Adds metrics `postgresql.database_connections` and `postgresql.percent_database_usage_connections` to support per logical database connection monitoring ([#22999](https://github.com/DataDog/integrations-core/pull/22999))

***Fixed***:

* Respect exclude_hostname config parameter for debug metrics. If this setting is not respected, we can still submit metrics with a hostname tag, which can have undesirable effects throughout the platform. For example, a host can appear in the Host list where it should not. ([#22938](https://github.com/DataDog/integrations-core/pull/22938))
* Polish fleet-configurable spec descriptions. ([#22967](https://github.com/DataDog/integrations-core/pull/22967))
* Remove incorrect deprecation warning from Postgres config ([#23044](https://github.com/DataDog/integrations-core/pull/23044))
* Improve descriptions ([#23047](https://github.com/DataDog/integrations-core/pull/23047))
* Remove `empty_default_hostname` warning. The Cluster Agent injects this option unconditionally on cluster checks, causing a confusing warning that customers cannot prevent. ([#23082](https://github.com/DataDog/integrations-core/pull/23082))
* Bump `datadog-checks-base` to `>=37.34.1`. Notable changes:
    - Fix schema collection silently dropping all collected metadata when the last discovered database has no tables. ([#22880](https://github.com/DataDog/integrations-core/pull/22880))
    - Reduce allocations in `StatementMetrics` by deferring dict construction and updating the previous-statements cache in place. ([#23075](https://github.com/DataDog/integrations-core/pull/23075))
    - Improve compile-time error messages for invalid syntax in DB query extras expressions. ([#23140](https://github.com/DataDog/integrations-core/pull/23140)) ([#23282](https://github.com/DataDog/integrations-core/pull/23282))

## 23.6.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 23.5.0 / 2026-03-18

***Added***:

* Update dependencies ([#22707](https://github.com/DataDog/integrations-core/pull/22707))

***Fixed***:

* Fix a bug where `cloud_metadata.aws.instance_endpoint` was not populated for auto-detected RDS hosts, which could prevent query metrics from being properly associated with the database instance in the UI ([#22744](https://github.com/DataDog/integrations-core/pull/22744))

## 23.4.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

***Fixed***:

* Update conf.yaml to display 'default' field defined in spec.yaml ([#21744](https://github.com/DataDog/integrations-core/pull/21744))
* Fixes collect_wal_metrics config default on 9.6 and below to correctly default to disabled ([#22377](https://github.com/DataDog/integrations-core/pull/22377))
* Avoid holding onto Postgres settings data between checks to free up memory ([#22469](https://github.com/DataDog/integrations-core/pull/22469))
* Exclude system and cloud provider admin databases from schema collection by default ([#22470](https://github.com/DataDog/integrations-core/pull/22470))
* Fix `replication_role` tag not updating correctly after a PostgreSQL failover or promotion. ([#22538](https://github.com/DataDog/integrations-core/pull/22538))
* Fix relations index metrics query to correctly exclude pg_toast tables and system catalog indexes, reducing unnecessary metric submissions and tag cardinality. ([#22597](https://github.com/DataDog/integrations-core/pull/22597))
* Remove unused PARTITION_ACTIVITY_QUERY that was never called in the schema collector. ([#22608](https://github.com/DataDog/integrations-core/pull/22608))
* Updates collect_raw_query_statements config description ([#22611](https://github.com/DataDog/integrations-core/pull/22611))
* Fix a truthy check on AWS authentication fallback logic ([#22614](https://github.com/DataDog/integrations-core/pull/22614))

## 23.3.4 / 2026-01-21 / Agent 7.76.0

***Fixed***:

* Correct postgres Unix socket path example in conf.yaml.example ([#22200](https://github.com/DataDog/integrations-core/pull/22200))
* Fix KeyError in statement metrics when available metric columns change between collection cycles. ([#22318](https://github.com/DataDog/integrations-core/pull/22318))
  Optimize StatementMetrics cache to only store fields we need to compute statement metrics. ([#22358](https://github.com/DataDog/integrations-core/pull/22358)) ([#22376](https://github.com/DataDog/integrations-core/pull/22376))

## 23.3.3 / 2025-12-16 / Agent 7.74.0

***Fixed***:

* Fix missing table owner and toast table fields in Postgres schema collection.
  Omit empty tables from collection.
  Fix the missing description in Postgres schema databases.
  Add snapshot tests for Postgres schema collection. ([#22134](https://github.com/DataDog/integrations-core/pull/22134))

## 23.3.2 / 2025-12-16

***Fixed***:

* Fixes a regression introduced in ([#21347](https://github.com/DataDog/integrations-core/pull/21347)) that caused us to cache recently seen FQT events for 0.36 seconds instead of 3600 seconds ([#22113](https://github.com/DataDog/integrations-core/pull/22113))

## 23.3.1 / 2025-12-15

***Fixed***:

* Fixed collection of Postgres schema owners. ([#22101](https://github.com/DataDog/integrations-core/pull/22101))

## 23.3.0 / 2025-11-26

***Added***:

* Migrate PostgreSQL to a new schema collector, which provides improved performance in the Agent and allows the backend to handle larger schema collections ([#21727](https://github.com/DataDog/integrations-core/pull/21727))
* PG: Add sent, write, flush, and replay metrics for pg_stat_replication ([#21844](https://github.com/DataDog/integrations-core/pull/21844))
* Upgrade base version for Postgres, MySQL, and SQLServer ([#21906](https://github.com/DataDog/integrations-core/pull/21906))
* Add support for Postgres 18 ([#21947](https://github.com/DataDog/integrations-core/pull/21947))

***Fixed***:

* Fix a bug where database_autodiscovery still tries to connect to the "postgres" DB if "postgres" is defined in the `exclude` field, but `dbname` isn't configured ([#21884](https://github.com/DataDog/integrations-core/pull/21884))
* Fix token expiration handling in Azure connection pool ([#21896](https://github.com/DataDog/integrations-core/pull/21896))
* Ensure database_autodiscovery `exclude` defaults are used ([#21927](https://github.com/DataDog/integrations-core/pull/21927))

## 23.2.0 / 2025-10-31 / Agent 7.73.0

***Added***:

* Add additional context to the database_identifier configuration description. ([#21575](https://github.com/DataDog/integrations-core/pull/21575))
* Resend Postgres initialization event every six hours to avoid event expiration ([#21702](https://github.com/DataDog/integrations-core/pull/21702))
* Bump base version for Postgres integration with fix for missed collection event ([#21776](https://github.com/DataDog/integrations-core/pull/21776))

***Fixed***:

* Improved Postgres spec documentation for query samples, explain plans, and AWS instance_endpoint ([#21682](https://github.com/DataDog/integrations-core/pull/21682))
* Fixes an issue querying table and index relation metrics on the public schema ([#21686](https://github.com/DataDog/integrations-core/pull/21686))
* Fix logic for only_custom_queries configuration option. ([#21708](https://github.com/DataDog/integrations-core/pull/21708))
* Fix handling health event tags in Postgres to allow for additional tags as an argument. ([#21764](https://github.com/DataDog/integrations-core/pull/21764))

## 23.1.2 / 2025-10-07 / Agent 7.72.0

***Fixed***:

* Backfill old keys in options passed from Postgres integration to SQL obfuscator ([#21557](https://github.com/DataDog/integrations-core/pull/21557))
* Fixes a collision issue when token based authentication is configured for multiple Postgres instances ([#21560](https://github.com/DataDog/integrations-core/pull/21560))

## 23.1.1 / 2025-10-03

***Fixed***:

* Remove ddagenthostname from metrics for Postgres, MySQL, and SQLServer ([#21523](https://github.com/DataDog/integrations-core/pull/21523))

## 23.1.0 / 2025-10-02

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Add gauge postgresql.locks.idle_in_transaction_age to measure age (s) of idle-in-transaction sessions holding exclusive relation locks; tags: pid, db, session_user, app, client_hostname, lock_mode, relation, relation_owner; limit 100 rows. ([#21182](https://github.com/DataDog/integrations-core/pull/21182))
* Add agent health event for Postgres config validation ([#21347](https://github.com/DataDog/integrations-core/pull/21347))
* Refactor Postgres configuration with fixes and clarifications on default values ([#21347](https://github.com/DataDog/integrations-core/pull/21347))
* PG: Handle locks without relations like transactionid or virtualxid locks ([#21393](https://github.com/DataDog/integrations-core/pull/21393))
* Add tombstone fields for Postgres schema collection ([#21431](https://github.com/DataDog/integrations-core/pull/21431))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

***Fixed***:

* Compile and reuse regex patterns ([#21317](https://github.com/DataDog/integrations-core/pull/21317))
* Fixed support for refreshing IAM authentication and Azure Managed Identity tokens ([#21503](https://github.com/DataDog/integrations-core/pull/21503))

## 23.0.2 / 2025-10-03 / Agent 7.71.1

***Fixed***:

* Remove ddagenthostname from metrics for Postgres, MySQL, and SQLServer ([#21523](https://github.com/DataDog/integrations-core/pull/21523))

## 23.0.1 / 2025-09-24 / Agent 7.71.0

***Fixed***:

* Updated to build psycopg from source to fix a problem with FIPS compatibility ([#21074](https://github.com/DataDog/integrations-core/pull/21074))

## 23.0.0 / 2025-09-05

***Changed***:

* Bump minimum datadog_checks_base to 37.18.0 ([#21238](https://github.com/DataDog/integrations-core/pull/21238))

***Added***:

* Update core tags with agent host name for DB integrations(postgres, mysql, sqlserver) ([#20991](https://github.com/DataDog/integrations-core/pull/20991))
* Enable collect_settings by default for DBM enabled integrations ([#21172](https://github.com/DataDog/integrations-core/pull/21172))
* Add Postgres Health class for submitting Postgres health events ([#21193](https://github.com/DataDog/integrations-core/pull/21193))
* Update dependencies ([#21217](https://github.com/DataDog/integrations-core/pull/21217))

## 22.18.0 / 2025-09-04 / Agent 7.70.1

***Added***:

* Upgrade to psycopg3 ([#21173](https://github.com/DataDog/integrations-core/pull/21173))

## 22.17.0 / 2025-08-07 / Agent 7.70.0

***Added***:

* PG: Add valid tag to index metrics ([#20731](https://github.com/DataDog/integrations-core/pull/20731))
* PG: Add per index blocks hit and blocks read ([#20767](https://github.com/DataDog/integrations-core/pull/20767))

***Fixed***:

* Fixed a bug where the AWS configuration was overwritten for the Postgres integration ([#20774](https://github.com/DataDog/integrations-core/pull/20774))
* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))
* Avoid sending empty Postgres extensions and settings payloads ([#20939](https://github.com/DataDog/integrations-core/pull/20939))

## 22.16.0 / 2025-07-29 / Agent 7.69.0

***Added***:

* Reverts upgrade to psycopg3 ([#20885](https://github.com/DataDog/integrations-core/pull/20885))
* Reverts the fix to the `e.pgerror` ([#20883](https://github.com/DataDog/integrations-core/pull/20883))

## 22.15.1 / 2025-07-25

***Fixed***:

* Fixes the reference to the now non-existent `e.pgerror` ([#20848](https://github.com/DataDog/integrations-core/pull/20848))

## 22.15.0 / 2025-07-10

***Added***:

* PG: Add recovery prefetch metrics ([#20464](https://github.com/DataDog/integrations-core/pull/20464))
* Update dependencies ([#20561](https://github.com/DataDog/integrations-core/pull/20561))
* PG: Add wait events counts from pg_stat_activity ([#20588](https://github.com/DataDog/integrations-core/pull/20588))
* Upgrade psycopg to version 3 for Postgres integration ([#20617](https://github.com/DataDog/integrations-core/pull/20617))

***Fixed***:

* Remove relative imports for non parent modules ([#20646](https://github.com/DataDog/integrations-core/pull/20646))

## 22.14.2 / 2025-07-02 / Agent 7.68.0

***Fixed***:

* Ensure extension IDs are sent as text, not integer ([#20605](https://github.com/DataDog/integrations-core/pull/20605))

## 22.14.1 / 2025-06-26

***Fixed***:

* checking wal_level and if is aurora before querying for control checkpoint metrics ([#20500](https://github.com/DataDog/integrations-core/pull/20500))

## 22.14.0 / 2025-06-12

***Added***:

* Collect and forward list of PostgreSQL extensions ([#20266](https://github.com/DataDog/integrations-core/pull/20266))
* Update dependencies ([#20399](https://github.com/DataDog/integrations-core/pull/20399)), ([#20470](https://github.com/DataDog/integrations-core/pull/20470))
* Added a configuration option to support SQL_ASCII encoded Postgres databases with clients making requests in other encodings ([#20441](https://github.com/DataDog/integrations-core/pull/20441))

***Fixed***:

* Check for aws extensions before querying aurora_version() ([#20310](https://github.com/DataDog/integrations-core/pull/20310))
* Allow EXPLAIN on multi-statement SQL where one or more SET commands appear before another supported statement type ([#20319](https://github.com/DataDog/integrations-core/pull/20319))
* Checks wal_level before collecting control checkpoint metrics ([#20490](https://github.com/DataDog/integrations-core/pull/20490))

## 22.13.1 / 2025-05-19 / Agent 7.67.0

***Fixed***:

* fix Postgresql replication stat metrics to include `replication.` prefix ([#20316](https://github.com/DataDog/integrations-core/pull/20316))

## 22.13.0 / 2025-05-15

***Added***:

* Enable HA agent support for DBM integrations ([#20124](https://github.com/DataDog/integrations-core/pull/20124))
* Include foreign tables in DBM agent schema collection ([#20137](https://github.com/DataDog/integrations-core/pull/20137))
* Make owner of schemas to be ignored during collection configurable ([#20153](https://github.com/DataDog/integrations-core/pull/20153))
* Update dependencies ([#20215](https://github.com/DataDog/integrations-core/pull/20215))

***Fixed***:

* Fixed bug where we fail to explain parameterized queries that have no parameters. *Note: Does not include fix from 22.12.1* ([#20243](https://github.com/DataDog/integrations-core/pull/20243))

## 22.12.1 / 2025-05-19 / Agent 7.66.0

***Fixed***:

* fix Postgresql replication stat metrics to include `replication.` prefix. *Note: This fix is not included in 22.13.0* ([#20316](https://github.com/DataDog/integrations-core/pull/20316))

## 22.12.0 / 2025-05-14

***Added***:

* Add exclude_hostname option to specs ([#20259](https://github.com/DataDog/integrations-core/pull/20259))

## 22.11.0 / 2025-04-22

***Added***:

* Create exclude_hostname option for Postgres, MySQL, and SQLServer ([#20094](https://github.com/DataDog/integrations-core/pull/20094))
* Added query call count `calls` to StatementMetrics execution indicators to filter out false positives from normalized queries being evicted and re-inserted with same call count and slight duration change. ([#20096](https://github.com/DataDog/integrations-core/pull/20096))

## 22.10.0 / 2025-04-18

***Added***:

* Added a new configuration option `database_identifier.template`. Use this template to specify the unique identifier for a database instance, separate from the underlying host.
  The `empty_default_hostname` configuration option is now respected and will omit the `host` tag from database instances when enabled. ([#19341](https://github.com/DataDog/integrations-core/pull/19341))

## 22.9.0 / 2025-04-17

***Added***:

* Update dependencies ([#19962](https://github.com/DataDog/integrations-core/pull/19962))
* Postgres: Add checkpoint byte delay metric ([#20017](https://github.com/DataDog/integrations-core/pull/20017))
* add replication slot information and replication slot type to postgres replication stat metric ([#20035](https://github.com/DataDog/integrations-core/pull/20035))

***Fixed***:

* Add handling for IndeterminateDatatype error in explain plan collection ([#19969](https://github.com/DataDog/integrations-core/pull/19969))
* Add handling for UndefinedFunction error in explain plan collection ([#19998](https://github.com/DataDog/integrations-core/pull/19998))

## 22.8.0 / 2025-03-19 / Agent 7.65.0

***Added***:

* Update dependencies ([#19687](https://github.com/DataDog/integrations-core/pull/19687))
* When Amazon adds Extended Support to older Postgres versions, they update the version string to a format we are currently unable to parse. This adds the ability to parse those versions. Here is an example announcement where they communicate such a version string: https://aws.amazon.com/about-aws/whats-new/2024/12/amazon-rds-postgresql-minor-11-22-rds-20241121/ ([#19773](https://github.com/DataDog/integrations-core/pull/19773))

***Fixed***:

* Omit .* regex filter to avoid unnecessary work in query ([#19470](https://github.com/DataDog/integrations-core/pull/19470))

## 22.7.0 / 2025-02-26 / Agent 7.64.0

***Added***:

* Add support for Postgres 17 ([#19625](https://github.com/DataDog/integrations-core/pull/19625))

## 22.6.1 / 2025-02-25

***Fixed***:

* When collecting Postgres setttings, only trigger the activations extensions that are installed in default namespaces. ([#19694](https://github.com/DataDog/integrations-core/pull/19694))

## 22.6.0 / 2025-02-20

***Added***:

* Add support for collecting raw query statements and explain plans when `collect_raw_query_statement.enabled` is true. ([#19493](https://github.com/DataDog/integrations-core/pull/19493))
* Update dependencies ([#19576](https://github.com/DataDog/integrations-core/pull/19576))

***Fixed***:

* Split Postgres query metrics payload to conform to max payload size and enable larger query metrics collection ([#19582](https://github.com/DataDog/integrations-core/pull/19582))
* Fix exception handling for auto discovered databases ([#19586](https://github.com/DataDog/integrations-core/pull/19586))

## 22.5.1 / 2025-01-29 / Agent 7.63.0

***Fixed***:

* Revert "Upgrade postgres to psycopg3" due to instability in testing ([#19499](https://github.com/DataDog/integrations-core/pull/19499))

## 22.5.0 / 2025-01-25

***Added***:

* Upgrade psycopg to version 3 for Postgres integration ([#19322](https://github.com/DataDog/integrations-core/pull/19322))
* Add index state attributes (is_unique, is_exclusion, is_immediate, is_clustered, is_valid, is_checkxmin, is_ready, is_live, is_replident, is_partial) from pg_index to PostgreSQL schema collection for enhanced index property visibility. ([#19406](https://github.com/DataDog/integrations-core/pull/19406))
* Update dependencies ([#19430](https://github.com/DataDog/integrations-core/pull/19430))

***Fixed***:

* Resolved an issue in `QUERY_PG_CLASS` where multiple locks on the same table in `PG_LOCKS` caused duplicate rows, leading to inaccurate rate metric like `postgresql.rows_inserted`, `postgresql.rows_updated`, or `postgresql.rows_deleted`. ([#19351](https://github.com/DataDog/integrations-core/pull/19351))
* Bump datadog-checks-base version ([#19478](https://github.com/DataDog/integrations-core/pull/19478))

## 22.4.0 / 2024-12-26 / Agent 7.62.0

***Added***:

* Add postgresql.relation.xmin metric ([#19218](https://github.com/DataDog/integrations-core/pull/19218))

***Fixed***:

* Fix check for Postgres collect query activity to avoid bugs with in-flight duration and missing blocking pids ([#19271](https://github.com/DataDog/integrations-core/pull/19271))

## 22.3.0 / 2024-11-28 / Agent 7.61.0

***Added***:

* Submit database_hostname with database instance and metrics for MySQL, Postgres, and SQLServer ([#18969](https://github.com/DataDog/integrations-core/pull/18969))
* Track logical replication slot catalog_xmin age ([#19083](https://github.com/DataDog/integrations-core/pull/19083))

***Fixed***:

* Add alloydbadmin & alloydbmetadata to default list of databases to exclude from autodiscovery and databases to ignore to prevent failures on GCP AlloyDB for PostgreSQL. ([#19061](https://github.com/DataDog/integrations-core/pull/19061))

## 22.2.0 / 2024-11-06 / Agent 7.60.0

***Added***:

* Include port as part of database instance metadata for MySQL and Postgres ([#18966](https://github.com/DataDog/integrations-core/pull/18966))

## 22.1.0 / 2024-10-31

***Added***:

* Add `service` configured in integration init_config or instance config to the DBM events payload. The configured `service` will be converted to tag `service:<SERVICE>` and applied to query metrics, query samples and explain plans. ([#18846](https://github.com/DataDog/integrations-core/pull/18846))

***Fixed***:

* Use specific databases for template on postgres ignore ([#18807](https://github.com/DataDog/integrations-core/pull/18807))
* Fix unicode decode error from Azure PostgreSQL Flexible Server ([#18938](https://github.com/DataDog/integrations-core/pull/18938))

## 22.0.3 / 2024-10-23 / Agent 7.59.0

***Fixed***:

* Fix `UnboundLocalError` in postgres schema collection, ensuring proper reset of `_is_schemas_collection_in_progress` to allow consecutive collections. ([#18870](https://github.com/DataDog/integrations-core/pull/18870))

## 22.0.2 / 2024-10-18

***Fixed***:

* Revert "Parse each row of pg_stat_activity separately inside a try/catch (#18762)" ([#18866](https://github.com/DataDog/integrations-core/pull/18866))

## 22.0.1 / 2024-10-14

***Fixed***:

* Wrap schema collection attempt in try/except block to catch collection exceptions ([#18788](https://github.com/DataDog/integrations-core/pull/18788))

## 22.0.0 / 2024-10-04

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))
* Add `keep_json_path` to `obfuscator_options` to allow users to control whether JSON paths following JSON operators in SQL statements should be obfuscated. By default, these paths are treated as literals and are obfuscated to `?`. ([#18726](https://github.com/DataDog/integrations-core/pull/18726))
* Add additional debug logging to help with schema collection investigations ([#18754](https://github.com/DataDog/integrations-core/pull/18754))
* Add Postgres cross-org telemetry metrics. ([#18758](https://github.com/DataDog/integrations-core/pull/18758))

***Fixed***:

* Parse each row of `pg_stat_activity` separately inside a `try`/`catch` to avoid crashing on bad UTF8 data. ([#18762](https://github.com/DataDog/integrations-core/pull/18762))

## 21.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 20.0.0 / 2024-09-05

***Changed***:

* When password and `aws.region` are set and `aws.managed_authentication` is not set, password authentication will be used. IAM Token authentication used to be prioritized. ([#18331](https://github.com/DataDog/integrations-core/pull/18331))

***Added***:

* Added an option to specify default db agent uses to perform autodiscovery operations ([#18037](https://github.com/DataDog/integrations-core/pull/18037))
* Update the propagate_agent_tags setting. When set to `true`, the tags from the agent host are now added to the check's tags for all instances. ([#18358](https://github.com/DataDog/integrations-core/pull/18358))
* Add cluster_name as tag to PG metrics ([#18402](https://github.com/DataDog/integrations-core/pull/18402))
* Update dependencies ([#18478](https://github.com/DataDog/integrations-core/pull/18478))

***Fixed***:

* Fix errors resulting from certain ignore_databases settings
  Clarified documentation on ignore_databases ([#18287](https://github.com/DataDog/integrations-core/pull/18287))
* Set the default port to 5432 when user don't provide one, this corrects the issue where the generated IAM authentication token is invalid when a port isn't provided. ([#18386](https://github.com/DataDog/integrations-core/pull/18386))

## 19.1.0 / 2024-08-09 / Agent 7.57.0

***Added***:

* Add global custom queries for Postgres ([#17993](https://github.com/DataDog/integrations-core/pull/17993))
* Added warning when SSL option for Postgres check is invalid ([#18047](https://github.com/DataDog/integrations-core/pull/18047))
* Allow filtering of schema collection in Postgres using regexes to include or exclude objects ([#18145](https://github.com/DataDog/integrations-core/pull/18145))
* Collect blk read/write time from pg_stat_database ([#18169](https://github.com/DataDog/integrations-core/pull/18169))
* Use QueryManager to collect `custom_queries` and `global_custom_queries`. `custom_queries` now supports configurable `collection_interval`. ([#18183](https://github.com/DataDog/integrations-core/pull/18183))
* Update dependencies ([#18187](https://github.com/DataDog/integrations-core/pull/18187))
* Add new config option `role_arn` to AWS managed authentication to support cross account IAM auth. ([#18228](https://github.com/DataDog/integrations-core/pull/18228))

***Fixed***:

* Fixed Postgres settings collection for common extensions ([#18043](https://github.com/DataDog/integrations-core/pull/18043))
* Fixed Postgres check crash when pg_stat_statements was not yet loaded ([#18081](https://github.com/DataDog/integrations-core/pull/18081))
* Remove schema collection and dependency on relation metrics. Instead a warning is issued when the missing metrics will impact which tables are collected.
  Removed the autodiscovery dependency on relation metrics; autodiscovery should now work even if relation metrics are not configured. ([#18144](https://github.com/DataDog/integrations-core/pull/18144))

## 19.0.1 / 2024-07-31 / Agent 7.56.0

***Fixed***:

* Emit dead/live toast rows as gauge ([#18009](https://github.com/DataDog/integrations-core/pull/18009))

## 19.0.0 / 2024-07-05

***Changed***:

* Drop explain plan errors to debug level.

  Explain plan collection can fail for any number of legitimate reasons, so avoid polluting the logs by logging them at the debug level. ([#17974](https://github.com/DataDog/integrations-core/pull/17974))

***Added***:

* Update dependencies ([#17817](https://github.com/DataDog/integrations-core/pull/17817)), ([#17953](https://github.com/DataDog/integrations-core/pull/17953))
* Add toast metrics to relation metrics and remove usage of pg_stat_user_tables ([#17897](https://github.com/DataDog/integrations-core/pull/17897))
* Add collect of metrics for buffer cache usage ([#17960](https://github.com/DataDog/integrations-core/pull/17960))

***Fixed***:

* Update config model names ([#17802](https://github.com/DataDog/integrations-core/pull/17802))
* Upgrade `azure-identity` dependency ([#17862](https://github.com/DataDog/integrations-core/pull/17862))
* Ignore DBM explain plan collection queries in query metrics. ([#17903](https://github.com/DataDog/integrations-core/pull/17903))

## 18.3.0 / 2024-05-31

***Added***:

* Added the following metrics from `pg_stat_io` when DBM is enabled. Only available with PostgreSQL 16 and newer
  - postgresql.io.evictions
  - postgresql.io.extends
  - postgresql.io.extend_time
  - postgresql.io.fsyncs
  - postgresql.io.fsync_time
  - postgresql.io.hits
  - postgresql.io.reads
  - postgresql.io.read_time
  - postgresql.io.writes
  - postgresql.io.write_time ([#17423](https://github.com/DataDog/integrations-core/pull/17423))
* Update dependencies ([#17424](https://github.com/DataDog/integrations-core/pull/17424)), ([#17519](https://github.com/DataDog/integrations-core/pull/17519))

***Fixed***:

* This un-reverts https://github.com/DataDog/integrations-core/pull/17187, which was reverted due to a flaw in the logic that could result in improper metric counts. The fixed version caches an initial state of pg_stat_statements and updates it with incremental partial query data. This allows the agent to only fetch full rows for queries that were called between check runs, while also accounting for queryids that can map to the same query_signature. ([#17554](https://github.com/DataDog/integrations-core/pull/17554))
* Send database instance metadata prior to check queries. This prevents a scenario where exceptions thrown during check execution can cause the database_instance resource to not be emitted. When the resource is not emitted, this can cause flapping in host tags. For example, a customer might see dbms:N/A for a period of time until a new database_instance resource is created. Moving this means it will always be sent, even if an unexepected exception is thrown during check execution. ([#17590](https://github.com/DataDog/integrations-core/pull/17590))
* Adds debug info for exceptions in custom queries and preserves running of the remaining queries ([#17679](https://github.com/DataDog/integrations-core/pull/17679))

## 18.2.2 / 2024-05-09 / Agent 7.54.0

***Fixed***:

* Decreased database instance collection interval from 1800 seconds to 300 seconds to improve reliability ([#17535](https://github.com/DataDog/integrations-core/pull/17535))

## 18.2.1 / 2024-04-30

***Fixed***:

* Fixed a bug where schemas with tables of the same name were incorrectly reporting indexes of those tables multiple times ([#17480](https://github.com/DataDog/integrations-core/pull/17480))

## 18.2.0 / 2024-04-26

***Added***:

* Added collect_checksum_metrics option to collect Postgres failed checksum counts for databases with it enabled. ([#17203](https://github.com/DataDog/integrations-core/pull/17203))
* Collect postgres setting parameter `source`, `sourcefile` and `pending_restart` from pg_settings ([#17250](https://github.com/DataDog/integrations-core/pull/17250))
* Collect the postgres table owner field in postgres schema payloads, which will be displayed in the database-monitoring schemas feature. ([#17314](https://github.com/DataDog/integrations-core/pull/17314))
* Update dependencies ([#17319](https://github.com/DataDog/integrations-core/pull/17319))
* Upgrade boto dependencies ([#17332](https://github.com/DataDog/integrations-core/pull/17332))
* Add new postgresql.running metric ([#17418](https://github.com/DataDog/integrations-core/pull/17418))
* Add fastpath tag to lock metrics ([#17451](https://github.com/DataDog/integrations-core/pull/17451))

***Fixed***:

* Fixed bug where `statement_timeout` setting incorrectly reflected integration connection value instead of database level
  - Adjusted `statement_timeout` to apply at the session level post-database connection.
  - Modified the `pg_settings` query to select `reset_val` when sourced from 'session', guaranteeing the retrieval of the accurate server-level setting. ([#17264](https://github.com/DataDog/integrations-core/pull/17264))
* Improved performance of database schema collection. ([#17381](https://github.com/DataDog/integrations-core/pull/17381))
* Fix default value for pg_stat_statements_view ([#17400](https://github.com/DataDog/integrations-core/pull/17400))

## 18.1.1 / 2024-04-17 / Agent 7.53.0

***Fixed***:

* Revert Postgres Optimization (#17187).

  This appears to lead to inflated metrics in certain cases. Removing this optimization while we fix the inflated metrics. ([#17397](https://github.com/DataDog/integrations-core/pull/17397))

## 18.1.0 / 2024-03-27

***Added***:

* Add config option `propagate_agent_tags` to propagate agent tags from `datadog.yaml` to postgres check. By default, the propagation is disabled. ([#17122](https://github.com/DataDog/integrations-core/pull/17122))

## 18.0.0 / 2024-03-22

***Changed***:

* PostgreSQL: Enable replication role tag by default ([#16895](https://github.com/DataDog/integrations-core/pull/16895))
* PostgreSQL: Optimise table count query. postgresql.table.count metric doesn't use max_relations parameter anymore and will always yield the total number of tables per schema. Parent table of partitions tables will also be included in the table count for PG 11, 12 and 13. All versions after PG 14 already included parent table. ([#17109](https://github.com/DataDog/integrations-core/pull/17109))

***Added***:

* Update dependencies ([#16899](https://github.com/DataDog/integrations-core/pull/16899)), ([#16963](https://github.com/DataDog/integrations-core/pull/16963))
* PostgreSQL: Add PostgreSQL server version as a tag ([#16900](https://github.com/DataDog/integrations-core/pull/16900))
* PostgreSQL: Add system_identifier as a metric tag ([#16911](https://github.com/DataDog/integrations-core/pull/16911))
* Set `collect_wal_metrics` to false will disable wal file metrics collection for all pg versions ([#16990](https://github.com/DataDog/integrations-core/pull/16990))
* Perform database connection health check at the start of check run ([#17007](https://github.com/DataDog/integrations-core/pull/17007))
* Added support for new query metrics wal_bytes, wal_records, and wal_fpi for PG versions >= 13. These metrics can now be accessed under postgresql.queries.wal_bytes, postgresql.queries.wal_records, and postgresql.queries.wal_fpi. In order to collect these metrics Database Monitoring must be enabled. ([#17144](https://github.com/DataDog/integrations-core/pull/17144))
* Added support for collecting total_plan_time, max_plan_time, mean_plan_time , min_plan_time, stddev_plan_time query metrics for PostgreSQL versions 13 and above.
  These new query metrics can now be accessed under postgresql.queries.total_plan_time, postgresql.queries.max_plan_time, postgresql.queries.mean_plan_time, postgresql.queries.min_plan_time, and postgresql.queries.stddev_plan_time.
  To collect these metrics Database monitoring needs to be enabled. You will also need to enable pg_stat_statements.track_planning in your database. ([#17148](https://github.com/DataDog/integrations-core/pull/17148))
* Tag postgres integration queries with service:datadog-agent ([#17156](https://github.com/DataDog/integrations-core/pull/17156))

***Fixed***:

* Performance optimization: Limit how many records are pulled from pg_stat_statements.

  There's no need to send a metric if no calls of a query have occurred since the last check. So this makes an additional up-front query to pg_stat_statements that pulls just enough data to create a mapping from queryid to calls which we cache in between runs. We then use that to determine what has been executed since the last check, and only query full metrics data for queries that have been executed.

  In the benchmark environment, this led to a 98% reduction in how many queries need to be returned to the Agent, which reduces Agent processing time, memory consumption, and network ingress. ([#17187](https://github.com/DataDog/integrations-core/pull/17187))
* Skip relations with granted AccessExclusiveLock to avoid relations metrics query timeout ([#17234](https://github.com/DataDog/integrations-core/pull/17234))
* Fix NoneType error in schema collection when partition tables have no activities ([#17235](https://github.com/DataDog/integrations-core/pull/17235))

## 17.0.0 / 2024-02-16 / Agent 7.52.0

***Changed***:

* Postgres schemas: don't exclude tables without metrics from schema collection ([#16834](https://github.com/DataDog/integrations-core/pull/16834))
* Don't require relation metrics to be enabled to collect schemas ([#16870](https://github.com/DataDog/integrations-core/pull/16870))

***Added***:

* Collect function & count metrics for auto discovered databases ([#16530](https://github.com/DataDog/integrations-core/pull/16530))
* Allow configuration of ignored patterns for settings collection, under the `ignored_settings_patterns` key ([#16634](https://github.com/DataDog/integrations-core/pull/16634))
* DBM integrations now defaulted to use new go-sqllexer pkg to obfuscate sql statements ([#16681](https://github.com/DataDog/integrations-core/pull/16681))
* Update dependencies ([#16788](https://github.com/DataDog/integrations-core/pull/16788))
* Bump dependencies ([#16858](https://github.com/DataDog/integrations-core/pull/16858))

***Fixed***:

* Update default table schema collection limit to 300 ([#16880](https://github.com/DataDog/integrations-core/pull/16880))

## 16.1.1 / 2024-01-15 / Agent 7.51.0

***Fixed***:

* Fix incompatibility issues with Python 3.9 and lower ([#16608](https://github.com/DataDog/integrations-core/pull/16608))
* Fix autovacuum metrics for postgres >= 10 ([#16612](https://github.com/DataDog/integrations-core/pull/16612))

## 16.1.0 / 2024-01-10

***Added***:

* When host auto discovery is enabled, do nothing and emit OK for check status ([#16540](https://github.com/DataDog/integrations-core/pull/16540))

***Fixed***:

* Fix vacuum age computation ([#16581](https://github.com/DataDog/integrations-core/pull/16581))

## 16.0.0 / 2024-01-05

***Changed***:

* Always use the database instance's resolved hostname for metrics regardless of how dbm and disable_generic_tags is set. For non-dbm customers or users of disable_generic_tags, this change will result in the host tag having a different value than before. It is possible that dashboards and monitors using the integration's metrics will need to be updated if they relied on the faulty host tagging. ([#16199](https://github.com/DataDog/integrations-core/pull/16199))

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))
* PostgreSQL: Add metrics for logical replication subscriptions ([#16191](https://github.com/DataDog/integrations-core/pull/16191))
* PostgreSQL: Add replication slots stats metric from pg_stat_replication_slots ([#16197](https://github.com/DataDog/integrations-core/pull/16197))
* Add managed_authentication config option to explicitly enable or disable AWS IAM Authentication and Azure Managed Identity Authentication ([#16221](https://github.com/DataDog/integrations-core/pull/16221))
* Add metrics tracking vacuum, analyze and cluster progress ([#16236](https://github.com/DataDog/integrations-core/pull/16236))
* PostgreSQL: Add granted tag to `postgresql.locks` metric ([#16268](https://github.com/DataDog/integrations-core/pull/16268))
* Add metrics tracking vacuum and analyze age ([#16272](https://github.com/DataDog/integrations-core/pull/16272))
* Create `postgresql.create_index.*` metrics tracking progress of index creation ([#16330](https://github.com/DataDog/integrations-core/pull/16330))
* Update dependencies ([#16394](https://github.com/DataDog/integrations-core/pull/16394)), ([#16448](https://github.com/DataDog/integrations-core/pull/16448)), ([#16502](https://github.com/DataDog/integrations-core/pull/16502))
* Add new obfuscator options to customize SQL obfuscation and normaliza… ([#16429](https://github.com/DataDog/integrations-core/pull/16429))

***Fixed***:

* PostgreSQL: Exclude manually launched vacuum from pg_stat_activity metrics ([#16206](https://github.com/DataDog/integrations-core/pull/16206))
* Exclude manual vacuum from reported xid and xmin age ([#16290](https://github.com/DataDog/integrations-core/pull/16290))
* Add rdsadmin to autodiscovery exclusion list ([#16396](https://github.com/DataDog/integrations-core/pull/16396))
* Emit correct error message when explain parameterized query fails ([#16516](https://github.com/DataDog/integrations-core/pull/16516))
* Improve edge case handling on partitioned table activity query  when a partitioned table has no children (partitioned sub-tables) ([#16517](https://github.com/DataDog/integrations-core/pull/16517))

## 15.3.1 / 2023-12-28 / Agent 7.50.2

***Fixed***:

* Revert "report sql obfuscation error count (#15990)" ([#16439](https://github.com/DataDog/integrations-core/pull/16439))

## 15.3.0 / 2023-11-10 / Agent 7.50.0

***Added***:

* Updated dependencies. ([#16154](https://github.com/DataDog/integrations-core/pull/16154))

***Fixed***:

* Remove an unnecessary print statement ([#15594](https://github.com/DataDog/integrations-core/pull/15594))
* * Fix edge-case causing potentially duplicate/wrong timeseries for activity metrics when `activity_metrics_excluded_aggregations` included `datname` ([#16106](https://github.com/DataDog/integrations-core/pull/16106)) ([#16106](https://github.com/DataDog/integrations-core/pull/16106))
* Database instance metadata payloads should not contain duplicate `db` tags ([#16146](https://github.com/DataDog/integrations-core/pull/16146))

## 15.2.0 / 2023-10-26

***Added***:

* Upgrade `psycopg2-binary` to `v2.9.8` ([#15949](https://github.com/DataDog/integrations-core/pull/15949))
* Add support for reporting SQL obfuscation errors ([#15990](https://github.com/DataDog/integrations-core/pull/15990))
* Emit postgres metrics queries operation time ([#16040](https://github.com/DataDog/integrations-core/pull/16040))
* Add obfuscation_mode config option to allow enabling obfuscation with go-sqllexer ([#16071](https://github.com/DataDog/integrations-core/pull/16071))

***Fixed***:

* Add cloudsqladmin to default list of databases to exclude from autodiscovery and databases to ignore to prevent failures on Postgres 15 on Google CloudSQL ([#16027](https://github.com/DataDog/integrations-core/pull/16027))
* Bump the minimum base check version to 34.1.0 ([#16062](https://github.com/DataDog/integrations-core/pull/16062))
* Collect Postgres size metrics for auto-discovered databases ([#16076](https://github.com/DataDog/integrations-core/pull/16076))

## 15.1.1 / 2023-10-17 / Agent 7.49.0

***Fixed***:

* Fix check cancellation timeout due to `DBMAsyncJob` cancellation being blocked ([#16028](https://github.com/DataDog/integrations-core/pull/16028))

## 15.1.0 / 2023-10-06

***Added***:

* Establish a dedicated main db connection to prevent the main thread db from closing prematurely ([#15962](https://github.com/DataDog/integrations-core/pull/15962))

## 15.0.0 / 2023-09-29

***Changed***:

* Update `ssl` default configuration to 'allow' ([#15917](https://github.com/DataDog/integrations-core/pull/15917))

***Added***:

* Update dependencies ([#15922](https://github.com/DataDog/integrations-core/pull/15922))

***Fixed***:

* Revise `postgresql.replication_delay` to function with archive WAL-driven replica ([#15925](https://github.com/DataDog/integrations-core/pull/15925))
* Prevent Postgres integration from collecting WAL metrics from Aurora instances that cannot be collected ([#15896](https://github.com/DataDog/integrations-core/pull/15896))
* Set lower log level for relations metrics truncated ([#15903](https://github.com/DataDog/integrations-core/pull/15903))

## 14.4.0 / 2023-09-19 / Agent 7.48.0

***Added***:

* Add schema collection to Postgres integration (#15484) ([#15866](https://github.com/DataDog/integrations-core/pull/15866))

## 14.3.0 / 2023-09-19

***Added***:

* Attempt to connect to the database and fail fast before trying to establish a connection pool ([#15839](https://github.com/DataDog/integrations-core/pull/15839))

***Fixed***:

* Revert psycopg3 upgrade ([#15859](https://github.com/DataDog/integrations-core/pull/15859))

## 14.2.4 / 2023-09-07

***Fixed***:

* Initialize pg_settings on Postgres check start and lazy load pg_settings if it's not set ([#15773](https://github.com/DataDog/integrations-core/pull/15773))

## 14.2.3 / 2023-09-06

***Fixed***:

* Set lower connection timeout on connection pool to avoid long running checks ([#15768](https://github.com/DataDog/integrations-core/pull/15768))

## 14.2.2 / 2023-09-05

***Fixed***:

* Pass timeout when connection pool closes ([#15724](https://github.com/DataDog/integrations-core/pull/15724))

## 14.2.1 / 2023-08-29

***Fixed***:

* Return Azure AD auth token in correct format ([#15701](https://github.com/DataDog/integrations-core/pull/15701))

## 14.2.0 / 2023-08-18

***Added***:

* Add schema collection to Postgres integration ([#15484](https://github.com/DataDog/integrations-core/pull/15484))
* Add support for sending `database_instance` metadata ([#15559](https://github.com/DataDog/integrations-core/pull/15559))
* Update dependencies for Agent 7.48 ([#15585](https://github.com/DataDog/integrations-core/pull/15585))
* Add support for authenticating through Azure Managed Identity ([#15609](https://github.com/DataDog/integrations-core/pull/15609))

***Fixed***:

* Fix explaining parameterized queries flood server logs ([#15612](https://github.com/DataDog/integrations-core/pull/15612))
* Update datadog-checks-base dependency version to 32.6.0 ([#15604](https://github.com/DataDog/integrations-core/pull/15604))
* Prevent `command already in progress` errors in the Postgres integration ([#15489](https://github.com/DataDog/integrations-core/pull/15489))

***Fixed***:

* Fix InstanceConfig loading error for `ssl` config because `true` is not a valid value. Please, use `require` instead of `true` ([#15611](https://github.com/DataDog/integrations-core/pull/15611))

## 14.1.0 / 2023-08-10

***Added***:

* Add support to ingest sys.configurations for SQL Server instances ([#15496](https://github.com/DataDog/integrations-core/pull/15496))
* Bump psycopg3 version && add timeouts on blocking functions ([#15492](https://github.com/DataDog/integrations-core/pull/15492))
* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))
* Add `max_connections` config option and enforce it in Postgres integration ([#15194](https://github.com/DataDog/integrations-core/pull/15194))
* Add database autodiscovery to Postgres integration ([#14811](https://github.com/DataDog/integrations-core/pull/14811))

***Fixed***:

* Fix error handling for psycopg3 err messages ([#15488](https://github.com/DataDog/integrations-core/pull/15488))
* Upgrade postgres check to psycopg3 ([#15411](https://github.com/DataDog/integrations-core/pull/15411))
* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 14.0.1 / 2023-07-13 / Agent 7.47.0

***Fixed***:

* Bump the minimum datadog-checks-base version ([#15238](https://github.com/DataDog/integrations-core/pull/15238))

## 14.0.0 / 2023-07-10

***Changed***:

* Require Python 3 for Postgres integration ([#14813](https://github.com/DataDog/integrations-core/pull/14813))

***Added***:

* Bump dependencies for Agent 7.47 ([#15145](https://github.com/DataDog/integrations-core/pull/15145))
* Add limited pool + LRU cache to MultiDatabaseConnectionPool ([#14786](https://github.com/DataDog/integrations-core/pull/14786))
* Rewrite Postgres size query and add `postgresql.relation.{tuples,pages,all_visible}` + toast_size metrics ([#14500](https://github.com/DataDog/integrations-core/pull/14500))
* Add metrics for timeline id and checkpoint delay ([#14759](https://github.com/DataDog/integrations-core/pull/14759))
* Add `postgresql.wal.*` metrics from `pg_stat_wal`  ([#13768](https://github.com/DataDog/integrations-core/pull/13768))
* PG: Add metrics for wal files: count, size and age ([#13725](https://github.com/DataDog/integrations-core/pull/13725))
*  Allow explain plan collection to be configured separately from activity collection in pg agent ([#14673](https://github.com/DataDog/integrations-core/pull/14673))
* Make cancel() synchronous in DBMAsyncJob ([#14717](https://github.com/DataDog/integrations-core/pull/14717))
* Postgres: Add `postgres.snapshot.{xmin,xmax,xip_count}` metric ([#13777](https://github.com/DataDog/integrations-core/pull/13777))
* Report per-index disk usage metrics for PostgreSQL ([#13880](https://github.com/DataDog/integrations-core/pull/13880)) Thanks [jcoleman](https://github.com/jcoleman).

***Fixed***:

* Fix version parsing of version strings with an edition suffix ([#14803](https://github.com/DataDog/integrations-core/pull/14803))
* Move cancel waiting logic to test functions for DBMAsyncJob  ([#14773](https://github.com/DataDog/integrations-core/pull/14773))
* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))
* Properly close db connections for metadata check on cancel ([#14709](https://github.com/DataDog/integrations-core/pull/14709))

## 13.7.0 / 2023-05-26 / Agent 7.46.0

***Added***:

* Support IAM-based RDS authentication ([#14581](https://github.com/DataDog/integrations-core/pull/14581))

## 13.6.0 / 2023-05-26

***Deprecated***:

* No longer test postgres 9.5 ([#14582](https://github.com/DataDog/integrations-core/pull/14582))

***Added***:

* Support ingesting pg_settings for `dbm` users ([#14577](https://github.com/DataDog/integrations-core/pull/14577))
* Enable explain parameterized query feature by default ([#14543](https://github.com/DataDog/integrations-core/pull/14543))
* Create `postgresql.uptime` metric ([#14470](https://github.com/DataDog/integrations-core/pull/14470))
* Add pgss dealloc metric ([#14289](https://github.com/DataDog/integrations-core/pull/14289))

***Fixed***:

* Fix pg_replication_slots query generating errors on posgres replica database with replication slot ([#14531](https://github.com/DataDog/integrations-core/pull/14531)) Thanks [boluwaji-deriv](https://github.com/boluwaji-deriv).
* Don't try to collect wal receiver if aurora is detected ([#14537](https://github.com/DataDog/integrations-core/pull/14537))
* Rename azure.name configuration key to azure.fully_qualified_domain_name ([#14532](https://github.com/DataDog/integrations-core/pull/14532))
* Fix query sampler producing constant errors about undefined parameters ([#14440](https://github.com/DataDog/integrations-core/pull/14440))

## 13.5.0 / 2023-04-14 / Agent 7.45.0

***Added***:

* Send resource_type/name for postgres integration metrics ([#14338](https://github.com/DataDog/integrations-core/pull/14338))
* Update dependencies ([#14357](https://github.com/DataDog/integrations-core/pull/14357))
* Add cloud_metadata to DBM event payloads ([#14313](https://github.com/DataDog/integrations-core/pull/14313))
* Add PostgreSQL replication conflict metrics from `pg_stat_database_conflicts` ([#13542](https://github.com/DataDog/integrations-core/pull/13542))
* Add new sessions metrics from PG14 ([#13723](https://github.com/DataDog/integrations-core/pull/13723))

***Fixed***:

* Reduce the number of idle connections opened when running explain plans across databases ([#14164](https://github.com/DataDog/integrations-core/pull/14164))

## 13.4.0 / 2023-03-03 / Agent 7.44.0

***Added***:

* Add resolved_hostname to metadata ([#14092](https://github.com/DataDog/integrations-core/pull/14092))
* Add `postgresql.replication_slot.*` metrics ([#14013](https://github.com/DataDog/integrations-core/pull/14013))
* Add `postgresql.wal_receiver.*` metrics ([#13852](https://github.com/DataDog/integrations-core/pull/13852))

***Fixed***:

* Avoid brief `postgresql.replication_delay` spikes after Postgres restart/reload ([#13796](https://github.com/DataDog/integrations-core/pull/13796))

## 13.3.0 / 2023-01-20 / Agent 7.43.0

***Added***:

* Add `application_name` to activity metrics and report oldest `backend_xmin`, `backend_xid` and `xact_start` ([#13523](https://github.com/DataDog/integrations-core/pull/13523))
* Add SLRU cache metrics for Postgres ([#13476](https://github.com/DataDog/integrations-core/pull/13476))
* Add `postgresql.replication.backend_xmin_age` metric and use `client_addr` as additional label ([#13413](https://github.com/DataDog/integrations-core/pull/13413))

***Fixed***:

* Update dependencies ([#13726](https://github.com/DataDog/integrations-core/pull/13726))
* Fix bug in replication role tag ([#13694](https://github.com/DataDog/integrations-core/pull/13694))
* Bump the base check dependency ([#13643](https://github.com/DataDog/integrations-core/pull/13643))

## 13.2.0 / 2022-12-09 / Agent 7.42.0

***Added***:

* Explain parameterized queries ([#13434](https://github.com/DataDog/integrations-core/pull/13434))
* Add deadlocks monotonic count metric ([#13374](https://github.com/DataDog/integrations-core/pull/13374))

***Fixed***:

* Update dependencies ([#13478](https://github.com/DataDog/integrations-core/pull/13478))
* Fix inflated query metrics when pg_stat_statements.max is set above 10k ([#13426](https://github.com/DataDog/integrations-core/pull/13426))
* Do not install psycopg2-binary on arm macs ([#13343](https://github.com/DataDog/integrations-core/pull/13343))

## 13.1.0 / 2022-10-31 / Agent 7.41.0

***Added***:

* Improve DBM explain plan error collection errors ([#13224](https://github.com/DataDog/integrations-core/pull/13224))

## 13.0.0 / 2022-10-28

***Removed***:

* Remove postgres tag truncation for metrics ([#13210](https://github.com/DataDog/integrations-core/pull/13210))

***Changed***:

* Update default configuration to collect postgres database by default ([#12999](https://github.com/DataDog/integrations-core/pull/12999))

***Added***:

* Add Agent settings to log original unobfuscated strings ([#12926](https://github.com/DataDog/integrations-core/pull/12926))

***Fixed***:

* Fix deprecation warnings with `semver` ([#12967](https://github.com/DataDog/integrations-core/pull/12967))
* Honor `ignore_databases` in query metrics collection ([#12998](https://github.com/DataDog/integrations-core/pull/12998))

## 12.5.1 / 2022-08-05 / Agent 7.39.0

***Fixed***:

* Dependency updates ([#12653](https://github.com/DataDog/integrations-core/pull/12653))
* Escape underscore in LOCK_METRICS query ([#12652](https://github.com/DataDog/integrations-core/pull/12652))
* Fix operator precedence in relation filter ([#12645](https://github.com/DataDog/integrations-core/pull/12645)) Thanks [jonremy](https://github.com/jonremy).
* Use readonly connections ([#12608](https://github.com/DataDog/integrations-core/pull/12608))
* Add missing arguments to log statement ([#12499](https://github.com/DataDog/integrations-core/pull/12499)) Thanks [carobme](https://github.com/carobme).

## 12.5.0 / 2022-06-27 / Agent 7.38.0

***Added***:

* Track blk_read_time and blk_write_time for Postgres databases if track_io_timing is enabled ([#12380](https://github.com/DataDog/integrations-core/pull/12380))

***Fixed***:

* Fix Postgres calculation of blk_read_time and blk_write_time metrics ([#12399](https://github.com/DataDog/integrations-core/pull/12399))

## 12.4.0 / 2022-05-15 / Agent 7.37.0

***Added***:

* Add option to keep alias and dollar quote functions in postgres (`keep_sql_alias` and `keep_dollar_quoted_func`) ([#12019](https://github.com/DataDog/integrations-core/pull/12019))
* Add support to ingest cloud_metadata for DBM host linking ([#11987](https://github.com/DataDog/integrations-core/pull/11987))
* Add query_truncated field on activity rows ([#11885](https://github.com/DataDog/integrations-core/pull/11885))

***Fixed***:

* Fix uncommented parent options ([#12013](https://github.com/DataDog/integrations-core/pull/12013))

## 12.3.2 / 2022-04-20 / Agent 7.36.0

***Fixed***:

* Fix activity and sample host reporting ([#11855](https://github.com/DataDog/integrations-core/pull/11855))

## 12.3.1 / 2022-04-14

***Fixed***:

* Update base version ([#11824](https://github.com/DataDog/integrations-core/pull/11824))

## 12.3.0 / 2022-04-05

***Added***:

* Upgrade dependencies ([#11726](https://github.com/DataDog/integrations-core/pull/11726))
* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Fix postgres activity inflated query durations ([#11765](https://github.com/DataDog/integrations-core/pull/11765))

## 12.2.0 / 2022-03-15

***Added***:

* Enable SQL metadata collection by default ([#11602](https://github.com/DataDog/integrations-core/pull/11602))

***Fixed***:

* Include SQL metadata in FQT ([#11640](https://github.com/DataDog/integrations-core/pull/11640))

## 12.1.1 / 2022-03-14 / Agent 7.35.0

***Fixed***:

* Cache pg_stat_activity columns for sampling query ([#11588](https://github.com/DataDog/integrations-core/pull/11588))

## 12.1.0 / 2022-02-19

***Added***:

* Add ability to collect blocking pids for queries run on postgres dbs ([#11497](https://github.com/DataDog/integrations-core/pull/11497))
* Add `pyproject.toml` file ([#11417](https://github.com/DataDog/integrations-core/pull/11417))
* Report known postgres database configuration errors as warnings ([#11209](https://github.com/DataDog/integrations-core/pull/11209))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))
* Update base version ([#11289](https://github.com/DataDog/integrations-core/pull/11289))
* Fix relations config parsing when multiple relations are specified ([#11195](https://github.com/DataDog/integrations-core/pull/11195))
* Fix license header dates in autogenerated files ([#11187](https://github.com/DataDog/integrations-core/pull/11187))

## 12.0.4 / 2022-02-03 / Agent 7.34.0

***Fixed***:

* Update base version ([#11289](https://github.com/DataDog/integrations-core/pull/11289))

## 12.0.3 / 2022-01-27

***Fixed***:

* Fix relations config parsing when multiple relations are specified ([#11195](https://github.com/DataDog/integrations-core/pull/11195))

## 12.0.2 / 2022-01-21

***Fixed***:

* Fix license header dates in autogenerated files ([#11187](https://github.com/DataDog/integrations-core/pull/11187))

## 12.0.1 / 2022-01-13

***Fixed***:

* Update base version ([#11116](https://github.com/DataDog/integrations-core/pull/11116))

## 12.0.0 / 2022-01-08

***Changed***:

* Improve internal explain error troubleshooting metrics ([#10933](https://github.com/DataDog/integrations-core/pull/10933))

***Added***:

* Add statement metadata to events and metrics payload ([#10879](https://github.com/DataDog/integrations-core/pull/10879))
* Add the option to set a reported hostname (Postgres) ([#10682](https://github.com/DataDog/integrations-core/pull/10682))
* Add new metric for waiting queries where state is active ([#10734](https://github.com/DataDog/integrations-core/pull/10734)) Thanks [jfrost](https://github.com/jfrost).

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))
* Bump cachetools ([#10742](https://github.com/DataDog/integrations-core/pull/10742))

## 11.1.1 / 2021-11-30 / Agent 7.33.0

***Fixed***:

* Add datname to connections query for postgresql.connections ([#10748](https://github.com/DataDog/integrations-core/pull/10748))

## 11.1.0 / 2021-11-13

***Added***:

* Add internal debug metric for explain error cache length ([#10616](https://github.com/DataDog/integrations-core/pull/10616))
* Add index bloat metric  ([#10431](https://github.com/DataDog/integrations-core/pull/10431))
* Add ssl configuration options to postgres integration ([#10429](https://github.com/DataDog/integrations-core/pull/10429))
* Add postgres vacuumed and autoanalyzed metrics ([#10350](https://github.com/DataDog/integrations-core/pull/10350)) Thanks [jeroenj](https://github.com/jeroenj).
* Add option to disable bloat metrics ([#10406](https://github.com/DataDog/integrations-core/pull/10406))

***Fixed***:

* Use optimized pg_stat_statements function to fetch the count of rows ([#10507](https://github.com/DataDog/integrations-core/pull/10507))

## 11.0.0 / 2021-10-26 / Agent 7.32.0

***Changed***:

* Change `postgresql.connections` metric collection when DBM is enabled  ([#10482](https://github.com/DataDog/integrations-core/pull/10482))

***Fixed***:

* Fix bug in PG activity collection interval logic ([#10487](https://github.com/DataDog/integrations-core/pull/10487))
* Upgrade datadog checks base to 23.1.5 ([#10466](https://github.com/DataDog/integrations-core/pull/10466))

## 10.0.0 / 2021-10-04

***Changed***:

* Add option to disable generic tags ([#10099](https://github.com/DataDog/integrations-core/pull/10099))

***Added***:

* Add support for live queries feature  ([#9866](https://github.com/DataDog/integrations-core/pull/9866))
* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

***Fixed***:

* Bump datadog checks base version ([#10300](https://github.com/DataDog/integrations-core/pull/10300))
* Avoid re-explaining queries that cannot be explained ([#9941](https://github.com/DataDog/integrations-core/pull/9941))

## 9.0.2 / 2021-08-27 / Agent 7.31.0

***Fixed***:

* Fix missing caching of pg_settings ([#10006](https://github.com/DataDog/integrations-core/pull/10006))

## 9.0.1 / 2021-08-25

***Fixed***:

* Fix postgres collection_errors error reference ([#9982](https://github.com/DataDog/integrations-core/pull/9982))

## 9.0.0 / 2021-08-22

***Changed***:

* Update postgres obfuscator options config ([#9884](https://github.com/DataDog/integrations-core/pull/9884))
* Set a default statement timeout for postgres to 5s ([#9847](https://github.com/DataDog/integrations-core/pull/9847))
* Remove messages for integrations for OK service checks ([#9888](https://github.com/DataDog/integrations-core/pull/9888))

***Added***:

* Collect settings from pg_settings and submit pg_stat_statements metrics ([#9928](https://github.com/DataDog/integrations-core/pull/9928))
* Add agent version to postgres database monitoring payloads ([#9917](https://github.com/DataDog/integrations-core/pull/9917))

***Fixed***:

* Send the correct hostname with metrics when DBM is enabled ([#9865](https://github.com/DataDog/integrations-core/pull/9865))
* Revert "Upgrade `psycopg2` on Python 3" ([#9835](https://github.com/DataDog/integrations-core/pull/9835))

## 8.2.0 / 2021-08-03

***Added***:

* Add metric for estimated table bloat percentage ([#9786](https://github.com/DataDog/integrations-core/pull/9786))
* Collect WAL file age metric ([#9784](https://github.com/DataDog/integrations-core/pull/9784))

## 8.1.0 / 2021-07-26

***Added***:

* Add new relation metrics ([#9758](https://github.com/DataDog/integrations-core/pull/9758))
* Use `display_default` as a fallback for `default` when validating config models ([#9739](https://github.com/DataDog/integrations-core/pull/9739))

***Fixed***:

* Fix debug log formatting ([#9752](https://github.com/DataDog/integrations-core/pull/9752))

## 8.0.5 / 2021-07-21 / Agent 7.30.0

***Fixed***:

* Fix wrong errors related to pg_stat_statements setup ([#9733](https://github.com/DataDog/integrations-core/pull/9733))
* Bump `datadog-checks-base` version requirement ([#9719](https://github.com/DataDog/integrations-core/pull/9719))

## 8.0.4 / 2021-07-15

***Fixed***:

* fix incorrect `min_collection_interval` on DBM metrics payload ([#9696](https://github.com/DataDog/integrations-core/pull/9696))

## 8.0.3 / 2021-07-13

***Fixed***:

* fix None-version crash for DBM statement metrics ([#9692](https://github.com/DataDog/integrations-core/pull/9692))

## 8.0.2 / 2021-07-13

***Fixed***:

* Fix obfuscator options being converted into bytes rather than string ([#9677](https://github.com/DataDog/integrations-core/pull/9677))

## 8.0.1 / 2021-07-12

***Fixed***:

* fix broken error handling in reading of pg_settings ([#9672](https://github.com/DataDog/integrations-core/pull/9672))

## 8.0.0 / 2021-07-12

***Changed***:

* Change DBM `statement` config keys and metric terminology to `query` ([#9664](https://github.com/DataDog/integrations-core/pull/9664))
* remove execution plan cost extraction ([#9632](https://github.com/DataDog/integrations-core/pull/9632))
* decouple DBM query metrics interval from check run interval ([#9657](https://github.com/DataDog/integrations-core/pull/9657))
* DBM statement_samples enabled by default, rename DBM-enabled key ([#9618](https://github.com/DataDog/integrations-core/pull/9618))
* Upgrade psycopg2-binary to 2.8.6 ([#9535](https://github.com/DataDog/integrations-core/pull/9535))

***Added***:

* Add DBM SQL obfuscator options ([#9640](https://github.com/DataDog/integrations-core/pull/9640))
* Add truncated statement indicator to postgres query sample events ([#9597](https://github.com/DataDog/integrations-core/pull/9597))
* Add better error handling/reporting for database errors when querying pg_stat_statements ([#9628](https://github.com/DataDog/integrations-core/pull/9628))
* Provide a reason for not having an execution plan (Postgres) ([#9563](https://github.com/DataDog/integrations-core/pull/9563))

***Fixed***:

* Fix insufficient rate limiting of statement samples  ([#9581](https://github.com/DataDog/integrations-core/pull/9581))
* log execution plan collection failure at debug level ([#9562](https://github.com/DataDog/integrations-core/pull/9562))
* Enable autocommit on all connections ([#9494](https://github.com/DataDog/integrations-core/pull/9494))

## 7.0.2 / 2021-06-03 / Agent 7.29.0

***Fixed***:

* Remove instance-level database tag from DBM metrics & events ([#9469](https://github.com/DataDog/integrations-core/pull/9469))

## 7.0.1 / 2021-06-01

***Fixed***:

* Bump minimum base package requirement ([#9449](https://github.com/DataDog/integrations-core/pull/9449))

## 7.0.0 / 2021-05-28

***Removed***:

* Remove unused query metric limit configuration ([#9377](https://github.com/DataDog/integrations-core/pull/9377))

***Changed***:

* Send database monitoring "full query text" events ([#9405](https://github.com/DataDog/integrations-core/pull/9405))
* Exclude `EXPLAIN` queries from `pg_stat_statements` ([#9358](https://github.com/DataDog/integrations-core/pull/9358))
* Extract relations logic to RelationsManager ([#9322](https://github.com/DataDog/integrations-core/pull/9322))
* Collect statement metrics & samples from all databases on host ([#9252](https://github.com/DataDog/integrations-core/pull/9252))
* Remove `service` event facet ([#9275](https://github.com/DataDog/integrations-core/pull/9275))
* Send database monitoring query metrics to new intake ([#9222](https://github.com/DataDog/integrations-core/pull/9222))

***Added***:

* Filter lock relation metrics by relkind ([#9323](https://github.com/DataDog/integrations-core/pull/9323))

***Fixed***:

* Allow strings in relations ([#9432](https://github.com/DataDog/integrations-core/pull/9432))
* Postgres 13 support for statement metrics ([#9365](https://github.com/DataDog/integrations-core/pull/9365))
* Fix erroneous postgres statement metrics on duplicate queries ([#9231](https://github.com/DataDog/integrations-core/pull/9231))

## 6.0.2 / 2021-04-27

***Fixed***:

* Revert way of checking if it's aurora ([#9224](https://github.com/DataDog/integrations-core/pull/9224))

## 6.0.1 / 2021-04-26 / Agent 7.28.0

***Fixed***:

* Fix config validation for `relations` ([#9242](https://github.com/DataDog/integrations-core/pull/9242))

## 6.0.0 / 2021-04-19

***Changed***:

* Submit DBM query samples via new aggregator API ([#9045](https://github.com/DataDog/integrations-core/pull/9045))

***Added***:

* Add runtime configuration validation ([#8971](https://github.com/DataDog/integrations-core/pull/8971))

***Fixed***:

* Fix wrong timestamp for DBM beta feature ([#9024](https://github.com/DataDog/integrations-core/pull/9024))

## 5.4.0 / 2021-03-07 / Agent 7.27.0

***Added***:

* Collect postgres statement samples & execution plans for deep database monitoring ([#8627](https://github.com/DataDog/integrations-core/pull/8627))
* Apply default limits to Postres statement metrics ([#8647](https://github.com/DataDog/integrations-core/pull/8647))

***Fixed***:

* Shutdown statement sampler thread on cancel ([#8766](https://github.com/DataDog/integrations-core/pull/8766))
* Improve orjson compatibility ([#8767](https://github.com/DataDog/integrations-core/pull/8767))

## 5.3.4 / 2021-02-19

***Fixed***:

* Fix query syntax ([#8661](https://github.com/DataDog/integrations-core/pull/8661))

## 5.3.3 / 2021-02-19

***Fixed***:

* Add dbstrict option to limit queries to specified databases ([#8643](https://github.com/DataDog/integrations-core/pull/8643))
* Rename config spec example consumer option `default` to `display_default` ([#8593](https://github.com/DataDog/integrations-core/pull/8593))

## 5.3.2 / 2021-02-01 / Agent 7.26.0

***Fixed***:

* Fix Postgres statements to remove information_schema query ([#8498](https://github.com/DataDog/integrations-core/pull/8498))
* Bump minimum package ([#8443](https://github.com/DataDog/integrations-core/pull/8443))
* Do not run replication metrics on newer aurora versions ([#8492](https://github.com/DataDog/integrations-core/pull/8492))

## 5.3.1 / 2020-12-11 / Agent 7.25.0

***Fixed***:

* Removed duplicated metrics ([#8116](https://github.com/DataDog/integrations-core/pull/8116))

## 5.3.0 / 2020-11-26

***Added***:

* Add new metrics for WAL based logical replication ([#8026](https://github.com/DataDog/integrations-core/pull/8026))

## 5.2.1 / 2020-11-10 / Agent 7.24.0

***Fixed***:

* Fix query tag to use the normalized query ([#7982](https://github.com/DataDog/integrations-core/pull/7982))
* Change `deep_database_monitoring` language from BETA to ALPHA ([#7947](https://github.com/DataDog/integrations-core/pull/7947))

## 5.2.0 / 2020-10-31

***Added***:

* Support postgres statement-level metrics for deep database monitoring ([#7852](https://github.com/DataDog/integrations-core/pull/7852))
* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

***Fixed***:

* Fix noisy log when not running on Aurora ([#7542](https://github.com/DataDog/integrations-core/pull/7542)) Thanks [lucasviecelli](https://github.com/lucasviecelli).

## 5.1.0 / 2020-09-09 / Agent 7.23.0

***Added***:

* Allow customizing application name in Postgres database ([#7528](https://github.com/DataDog/integrations-core/pull/7528))

***Fixed***:

* Fix PostgreSQL connection string when using ident authentication ([#7219](https://github.com/DataDog/integrations-core/pull/7219)) Thanks [verdie-g](https://github.com/verdie-g).

## 5.0.3 / 2020-09-02

***Fixed***:

* Cache version and is_aurora independently ([#7480](https://github.com/DataDog/integrations-core/pull/7480))
* Fix style for the latest release of Black ([#7438](https://github.com/DataDog/integrations-core/pull/7438))
* [datadog_checks_dev] Use consistent formatting for boolean values ([#7405](https://github.com/DataDog/integrations-core/pull/7405))

## 5.0.2 / 2020-08-10 / Agent 7.22.0

***Fixed***:

* Update logs config service field to optional ([#7209](https://github.com/DataDog/integrations-core/pull/7209))

## 5.0.1 / 2020-07-16

***Fixed***:

* Avoid aurora pg warnings ([#7123](https://github.com/DataDog/integrations-core/pull/7123))

## 5.0.0 / 2020-06-29 / Agent 7.21.0

***Changed***:

* Add `max_relations` config ([#6725](https://github.com/DataDog/integrations-core/pull/6725))

***Added***:

* Add config specs ([#6547](https://github.com/DataDog/integrations-core/pull/6547))

***Fixed***:

* Remove references to `use_psycopg2` ([#6975](https://github.com/DataDog/integrations-core/pull/6975))
* Fix template specs typos ([#6912](https://github.com/DataDog/integrations-core/pull/6912))
* Extract config to new class ([#6500](https://github.com/DataDog/integrations-core/pull/6500))

## 4.0.0 / 2020-05-17 / Agent 7.20.0

***Changed***:

* Postgres lock metrics are relation metrics ([#6498](https://github.com/DataDog/integrations-core/pull/6498))

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))
* Refactor multiple instance to single instance ([#6510](https://github.com/DataDog/integrations-core/pull/6510))

## 3.5.4 / 2020-04-04 / Agent 7.19.0

***Fixed***:

* Fix service check on unexpected exception ([#6196](https://github.com/DataDog/integrations-core/pull/6196))
* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))

## 3.5.3 / 2020-02-26 / Agent 7.18.0

***Fixed***:

* Rollback db connection when we get a 'FeatureNotSupported' exception ([#5882](https://github.com/DataDog/integrations-core/pull/5882))

## 3.5.2 / 2020-02-22

***Fixed***:

* Handle FeatureNotSupported errors in queries ([#5749](https://github.com/DataDog/integrations-core/pull/5749))

## 3.5.1 / 2020-02-13

***Fixed***:

* Filter out schemas in the queries directly ([#5710](https://github.com/DataDog/integrations-core/pull/5710))
* Refactor query_scope utility method ([#5433](https://github.com/DataDog/integrations-core/pull/5433))

## 3.5.0 / 2019-12-30 / Agent 7.17.0

***Added***:

* Add version metadata ([#4874](https://github.com/DataDog/integrations-core/pull/4874))

***Fixed***:

* Handle connection closed ([#5350](https://github.com/DataDog/integrations-core/pull/5350))

## 3.4.0 / 2019-12-02 / Agent 7.16.0

***Added***:

* Add lock_type tag to lock metric ([#5006](https://github.com/DataDog/integrations-core/pull/5006)) Thanks [tjwp](https://github.com/tjwp).
* Extract version utils and use semver for version comparison ([#4844](https://github.com/DataDog/integrations-core/pull/4844))

## 3.3.0 / 2019-10-30

***Added***:

* Upgrade psycopg2-binary to 2.8.4 ([#4840](https://github.com/DataDog/integrations-core/pull/4840))

***Fixed***:

* Remove multi instance from code ([#4831](https://github.com/DataDog/integrations-core/pull/4831))

## 3.2.1 / 2019-10-11 / Agent 6.15.0

***Fixed***:

* Add cache invalidation and better thread lock ([#4723](https://github.com/DataDog/integrations-core/pull/4723))

## 3.2.0 / 2019-09-10

***Added***:

* Add schema tag to Lock and Size metrics ([#3721](https://github.com/DataDog/integrations-core/pull/3721)) Thanks [fischaz](https://github.com/fischaz).

## 3.1.3 / 2019-09-04 / Agent 6.14.0

***Fixed***:

* Catch statement timeouts correctly ([#4501](https://github.com/DataDog/integrations-core/pull/4501))

## 3.1.2 / 2019-08-31

***Fixed***:

* Document new config option ([#4480](https://github.com/DataDog/integrations-core/pull/4480))

## 3.1.1 / 2019-08-30

***Fixed***:

* Fix query condition ([#4484](https://github.com/DataDog/integrations-core/pull/4484)) Thanks [dpierce-aledade](https://github.com/dpierce-aledade).

## 3.1.0 / 2019-08-24

***Added***:

* Make table_count_limit a parameter ([#3729](https://github.com/DataDog/integrations-core/pull/3729)) Thanks [fischaz](https://github.com/fischaz).
* Add postgresql application name to connection ([#4295](https://github.com/DataDog/integrations-core/pull/4295))

## 3.0.0 / 2019-07-12 / Agent 6.13.0

***Changed***:

* Add SSL support for psycopg2, remove pg8000 ([#4096](https://github.com/DataDog/integrations-core/pull/4096))

## 2.9.1 / 2019-07-04

***Fixed***:

* Fix tagging for custom queries using custom tags ([#3930](https://github.com/DataDog/integrations-core/pull/3930))

## 2.9.0 / 2019-06-20

***Added***:

* Add regex matching for per-relation metrics ([#3916](https://github.com/DataDog/integrations-core/pull/3916))

## 2.8.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Upgrade psycopg2-binary to 2.8.2 ([#3649](https://github.com/DataDog/integrations-core/pull/3649))
* Adhere to code style ([#3557](https://github.com/DataDog/integrations-core/pull/3557))

***Fixed***:

* Use configuration user for pgsql activity metric ([#3720](https://github.com/DataDog/integrations-core/pull/3720)) Thanks [fischaz](https://github.com/fischaz).
* Fix schema filtering on query relations ([#3449](https://github.com/DataDog/integrations-core/pull/3449)) Thanks [fischaz](https://github.com/fischaz).

## 2.7.0 / 2019-04-05 / Agent 6.11.0

***Added***:

* Adds an option to tag metrics with `replication_role` ([#2929](https://github.com/DataDog/integrations-core/pull/2929))
* Add `server` tag to metrics and service_check ([#2928](https://github.com/DataDog/integrations-core/pull/2928))

## 2.6.0 / 2019-03-11

***Added***:

* Support multiple rows for custom queries ([#3242](https://github.com/DataDog/integrations-core/pull/3242))

## 2.5.0 / 2019-02-18 / Agent 6.10.0

***Added***:

* Finish Python3 Support ([#2949](https://github.com/DataDog/integrations-core/pull/2949))

## 2.4.0 / 2019-01-04 / Agent 6.9.0

***Added***:

* Bump psycopg2-binary version to 2.7.5 ([#2799](https://github.com/DataDog/integrations-core/pull/2799))

## 2.3.0 / 2018-11-30 / Agent 6.8.0

***Added***:

* Include db tag with postgresql.locks metrics ([#2567](https://github.com/DataDog/integrations-core/pull/2567)) Thanks [sj26](https://github.com/sj26).
* Support Python 3 ([#2616](https://github.com/DataDog/integrations-core/pull/2616))

## 2.2.3 / 2018-10-14 / Agent 6.6.0

***Fixed***:

* Fix version detection for new development releases ([#2401](https://github.com/DataDog/integrations-core/pull/2401))

## 2.2.2 / 2018-09-11 / Agent 6.5.0

***Fixed***:

* Fix version detection for Postgres v10+ ([#2208](https://github.com/DataDog/integrations-core/pull/2208))

## 2.2.1 / 2018-09-06

***Fixed***:

*  Gracefully handle errors when performing custom_queries ([#2184](https://github.com/DataDog/integrations-core/pull/2184))
* Gracefully handle failed version regex match ([#2178](https://github.com/DataDog/integrations-core/pull/2178))

## 2.2.0 / 2018-09-04

***Added***:

* Add number of "idle in transaction" transactions and open transactions ([#2118](https://github.com/DataDog/integrations-core/pull/2118))
* Implement custom_queries and start deprecating custom_metrics ([#2043](https://github.com/DataDog/integrations-core/pull/2043))
* Re-enable instance tags for server metrics on Agent version 6 ([#2049](https://github.com/DataDog/integrations-core/pull/2049))
* Rename dependency psycopg2 to pyscopg2-binary ([#1842](https://github.com/DataDog/integrations-core/pull/1842))
* Correcting duplicate metric name, add index_rows_fetched ([#1762](https://github.com/DataDog/integrations-core/pull/1762))

***Fixed***:

* Fix Postgres version parsing for beta versions ([#2064](https://github.com/DataDog/integrations-core/pull/2064))
* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 2.1.3 / 2018-06-20 / Agent 6.4.0

***Fixed***:

* Fixed postgres verification script ([#1764](https://github.com/DataDog/integrations-core/pull/1764))

## 2.1.2 / 2018-06-07

***Security***:

* Update psycopg2 for security fixes ([#1538](https://github.com/DataDog/integrations-core/pull/1538))

***Fixed***:

* Fix function metrics tagging issue for no-args functions ([#1452](https://github.com/DataDog/integrations-core/pull/1452)) Thanks [zorgz](https://github.com/zorgz).

## 2.1.1 / 2018-05-11

***Fixed***:

* Adding db rollback when transaction fails in postgres metrics collection. See[#1193](https://github.com/DataDog/integrations-core/pull/1193).

## 2.1.0 / 2018-03-07

***Fixed***:

* Adding support for postgres 10 ([#1172](https://github.com/DataDog/integrations-core/issues/1172))

## 2.0.0 / 2018-02-13

***Deprecated***:

* Starting with agent6 the postgres check no longer tag server wide metrics with instance tags ([#1073](https://github)com/DataDog/integrations-core/issues/1073)

***Added***:

* Adding configuration for log collection in `conf.yaml`

## 1.2.1 / 2018-02-13

***Fixed***:

* Adding instance tags to service check See [#1042](https://github.com/DataDog/integrations-core/issues/1042)

## 1.2.0 / 2017-11-21

***Added***:

* Adding an option to include the default 'postgres' database when gathering stats [#740](https://github.com/DataDog/integrations-core/issues/740)

***Fixed***:

* Allows `schema` as tag for custom metrics when no schema relations have been defined See[#776](https://github.com/DataDog/integrations-core/issues/776)

## 1.1.0 / 2017-08-28

***Changed***:

* Deprecating "postgres.replication_delay_bytes" in favor of "postgresql.replication_delay_bytes". See[#639](https://github.com/DataDog/integrations-core/issues/639) and [#699](https://github.com/DataDog/integrations-core/issues/699), thanks to [@Erouan50](https://github.com/Erouan50)

***Fixed***:

* Allow specifying postgres port as string ([#607](https://github.com/DataDog/integrations-core/issues/607), thanks [@infothrill](https://github)com/infothrill)

## 1.0.3 / 2017-07-18

***Added***:

* Collect pg_stat_archiver stats in PG>=9.4.

## 1.0.2 / 2017-06-05

***Added***:

* Provide a meaningful error when custom metrics are misconfigured ([#446](https://github)com/DataDog/integrations-core/issues/446)

## 1.0.1 / 2017-03-22

***Changed***:

* bump psycopg2 to 2.7.1 ([#295](https://github.com/DataDog/integrations-core/issues/295))

## 1.0.0 / 2017-03-22

***Added***:

* adds postgres integration.
