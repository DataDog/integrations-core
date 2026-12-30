# CHANGELOG - mysql

<!-- towncrier release notes start -->

## 16.0.0 / 2026-12-22

***Changed***:

* Upgrade `pymysql` to 1.2.4, enabling TLS by default on TCP connections when advertised by the server and requiring TLS whenever any `ssl` option is configured. Servers with incompatible legacy TLS (such as MySQL 5.7 yaSSL) must set `ssl.mode: disabled` to opt out; Unix socket connections remain plaintext by default. ([#26335](https://github.com/DataDog/integrations-core/pull/26335))

***Fixed***:

* Consolidate MySQL check and DBM async job connections behind a unified connection manager. ([#26238](https://github.com/DataDog/integrations-core/pull/26238))
* Drop torn null-digest rows from `events_statements_summary_by_digest` and include `query_signature` in digest state keys to prevent counter compounding. ([#26320](https://github.com/DataDog/integrations-core/pull/26320))

## 15.25.0 / 2026-11-25

***Added***:

* Report Data Observability query timeouts and connection failures with structured error metadata. ([#25346](https://github.com/DataDog/integrations-core/pull/25346))
* Add the `collect_raw_query_statement` option to collect raw query statements and explain plans with their parameter values. ([#26110](https://github.com/DataDog/integrations-core/pull/26110))

***Fixed***:

* Fix unbounded memory growth in query metrics caused by retaining rows of deallocated prepared statements. ([#25927](https://github.com/DataDog/integrations-core/pull/25927))
* Mark query activity text read from `PROCESSLIST_INFO` as truncated when it reaches the 1024-byte limit. ([#26110](https://github.com/DataDog/integrations-core/pull/26110))

## 15.24.0 / 2026-10-29 / Agent 7.86.0

***Added***:

* Update dependencies ([#25599](https://github.com/DataDog/integrations-core/pull/25599))

***Fixed***:

* Exclude internal resource tags from the `database_instance` and settings metadata payloads, and send the same tags on both. ([#25692](https://github.com/DataDog/integrations-core/pull/25692))

## 15.23.0 / 2026-10-27 / Agent 7.85.0

***Security***:

* Update boto3 to 1.43.119, which drops the Sectigo root that anchors the compromised eMudhra intermediates. ([#25797](https://github.com/DataDog/integrations-core/pull/25797))

## 15.22.0 / 2026-10-01

***Added***:

* Rework schema collection onto the shared `SchemaCollector`, which streams schema metadata with snapshot markers. MySQL 8.0 and later use a single-query strategy and older versions use a chunked strategy that works on every supported version. ([#24653](https://github.com/DataDog/integrations-core/pull/24653))
* Update dependencies ([#25284](https://github.com/DataDog/integrations-core/pull/25284))

***Fixed***:

* Log obfuscation failures with repr so an embedded null cannot crash the job. ([#25344](https://github.com/DataDog/integrations-core/pull/25344))

## 15.21.0 / 2026-09-02 / Agent 7.84.0

***Added***:

* Add Data Observability async job for executing monitor queries delivered via Remote Configuration. ([#24798](https://github.com/DataDog/integrations-core/pull/24798))
* Add the ``mysql.uptime`` metric, reporting the number of seconds the server has been up. ([#24802](https://github.com/DataDog/integrations-core/pull/24802))
* Update dependencies ([#24817](https://github.com/DataDog/integrations-core/pull/24817))

***Fixed***:

* Pin ``explain_json_format_version`` to 1 so that collected execution plans keep the version 1 JSON format on MySQL 9.5 and later, where version 2 became the default. ([#24294](https://github.com/DataDog/integrations-core/pull/24294))
* Recommend the REFERENCES privilege in the MySQL schema collection insufficient-privileges warning and in the shipped sample configuration. ([#24739](https://github.com/DataDog/integrations-core/pull/24739))
* Fix a crash in the query activity job when statement instruments have ``TIMED = NO`` and a thread has more than one ``events_statements_current`` row. ([#24843](https://github.com/DataDog/integrations-core/pull/24843))
* Manage the DBM async jobs through the ``DatabaseCheck`` registry. ([#24936](https://github.com/DataDog/integrations-core/pull/24936))
* Fix Data Observability scheduling so queries with the same monitor ID execute independently. ([#24999](https://github.com/DataDog/integrations-core/pull/24999))
* Cache the Agent version instead of resolving it for every payload. ([#25022](https://github.com/DataDog/integrations-core/pull/25022))

## 15.20.0 / 2026-08-24 / Agent 7.83.0

***Security***:

* Bump cryptography to 50.0.0 to remediate CVE-2026-69247, GHSA-jwv3-5hgf-82ww, and GHSA-m2h6-j472-rp4c. ([#24948](https://github.com/DataDog/integrations-core/pull/24948))

## 15.19.0 / 2026-08-05

***Added***:

* Add the `binlog_size_metrics` option to skip binary log size collection. ([#24082](https://github.com/DataDog/integrations-core/pull/24082))
* Update dependencies ([#24321](https://github.com/DataDog/integrations-core/pull/24321))

***Fixed***:

* Fix MySQL query metrics inflation when new digest variants share a normalized query signature. ([#24194](https://github.com/DataDog/integrations-core/pull/24194))
* Standardize how the integration declares its Database Monitoring platform identifier, and bump the minimum ``datadog-checks-base`` version to 37.42.0. ([#24649](https://github.com/DataDog/integrations-core/pull/24649))

## 15.18.0 / 2026-07-08 / Agent 7.82.0

***Added***:

* Bump the minimum supported version of `datadog-checks-base` to 37.41.0. ([#24267](https://github.com/DataDog/integrations-core/pull/24267))

***Fixed***:

* Fix `mysql.index.reads`, `mysql.index.updates`, and `mysql.index.deletes` metrics by submitting them as monotonic counts instead of gauges, so they correctly reflect per-interval operations rather than cumulative `performance_schema` lifetime totals. ([#24125](https://github.com/DataDog/integrations-core/pull/24125))
* Fix MariaDB multi-channel replication reporting 0 channels by using `SHOW ALL REPLICAS STATUS` when no specific channel is configured. ([#24178](https://github.com/DataDog/integrations-core/pull/24178))
* Remove duplicated `agent_hostname` logic now provided by the `DatabaseCheck` base class. ([#24269](https://github.com/DataDog/integrations-core/pull/24269))
* Remove duplicated tags logic now provided by the `DatabaseCheck` base class. ([#24273](https://github.com/DataDog/integrations-core/pull/24273))
* Remove duplicated `database_identifier` logic now provided by the `DatabaseCheck` base class. ([#24277](https://github.com/DataDog/integrations-core/pull/24277))
* Change display priority of Postgres and MySQL to keep only the most important fields on top. ([#24287](https://github.com/DataDog/integrations-core/pull/24287))

## 15.17.2 / 2026-06-18 / Agent 7.81.0

***Fixed***:

* Bump cryptography to 48.0.1. ([#24073](https://github.com/DataDog/integrations-core/pull/24073))

## 15.17.1 / 2026-06-09

***Fixed***:

* Bump `datadog-checks-base` to `>=37.39.1`. ([#23950](https://github.com/DataDog/integrations-core/pull/23950))

## 15.17.0 / 2026-05-14 / Agent 7.80.0

***Added***:

* Collect additional statement metrics for sort operations, temporary table usage, and join strategies from events_statements_summary_by_digest. ([#23365](https://github.com/DataDog/integrations-core/pull/23365))
* Add metadata lock blocking detection to activity query for MySQL 8.0+. ([#23505](https://github.com/DataDog/integrations-core/pull/23505))
* Add collection of global wait event metrics from performance_schema for DBM-enabled instances. ([#23562](https://github.com/DataDog/integrations-core/pull/23562))

***Fixed***:

* Re-order configuration fields based on real-world usage data. ([#23272](https://github.com/DataDog/integrations-core/pull/23272))
* Use parameterized queries for table names in schema collection. ([#23366](https://github.com/DataDog/integrations-core/pull/23366))
* Use parameterized queries for replication channel configuration to safely handle special characters in channel names. ([#23581](https://github.com/DataDog/integrations-core/pull/23581))
* Fix schema collection query failure when MySQL ANSI_QUOTES sql_mode is enabled. ([#23593](https://github.com/DataDog/integrations-core/pull/23593))
* Log a warning when a 1045 access denied error occurs with no SSL configuration, hinting that SSL may be required by the MySQL instance. ([#23607](https://github.com/DataDog/integrations-core/pull/23607))

## 15.16.1 / 2026-04-28 / Agent 7.79.0

***Fixed***:

* Bump cryptography from 46.0.6 to 46.0.7 to address CVE-2026-39892. ([#23403](https://github.com/DataDog/integrations-core/pull/23403))

## 15.16.0 / 2026-04-15

***Added***:

* Update dependencies ([#22996](https://github.com/DataDog/integrations-core/pull/22996))

***Fixed***:

* Respect exclude_hostname config parameter for debug metrics. If this setting is not respected, we can still submit metrics with a hostname tag, which can have undesirable effects throughout the platform. For example, a host can appear in the Host list where it should not. ([#22938](https://github.com/DataDog/integrations-core/pull/22938))
* Polish fleet-configurable spec descriptions. ([#22967](https://github.com/DataDog/integrations-core/pull/22967))
* Bump `datadog-checks-base` to `>=37.34.1`. Notable changes:
    - Fix schema collection silently dropping all collected metadata when the last discovered database has no tables. ([#22880](https://github.com/DataDog/integrations-core/pull/22880))
    - Reduce allocations in `StatementMetrics` by deferring dict construction and updating the previous-statements cache in place. ([#23075](https://github.com/DataDog/integrations-core/pull/23075))
    - Improve compile-time error messages for invalid syntax in DB query extras expressions. ([#23140](https://github.com/DataDog/integrations-core/pull/23140)) ([#23282](https://github.com/DataDog/integrations-core/pull/23282))

## 15.15.1 / 2026-04-09 / Agent 7.78.0

***Fixed***:

* Bump `cryptography` to `==46.0.6` (CVE-2026-34073 / VULN-59768). ([#23223](https://github.com/DataDog/integrations-core/pull/23223))

## 15.15.0 / 2026-04-01

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 15.14.0 / 2026-03-18

***Added***:

* Update dependencies ([#22707](https://github.com/DataDog/integrations-core/pull/22707))

## 15.13.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))
* Support collecting both group replication and traditional primary/replica replication metrics simultaneously. This enables monitoring of hybrid MySQL topologies where a server participates in group replication while also having traditional replicas connected. ([#22485](https://github.com/DataDog/integrations-core/pull/22485))

## 15.12.0 / 2026-02-11 / Agent 7.76.0

***Security***:

* Bump `cryptography` to 46.0.5 ([#22607](https://github.com/DataDog/integrations-core/pull/22607))

## 15.11.2 / 2026-01-21

***Fixed***:

* Skip sample and explain plan collection when statement timer instrumentation is not enabled ([#22264](https://github.com/DataDog/integrations-core/pull/22264))
* Fixes a performance issue when collecting `mysql.performance.errors_raised` metric by switching to a global aggregation instead of a per-user aggregation that we aggregated manually. ([#22373](https://github.com/DataDog/integrations-core/pull/22373))
* Fix KeyError in statement metrics when available metric columns change between collection cycles. ([#22318](https://github.com/DataDog/integrations-core/pull/22318))
  Optimize StatementMetrics cache to only store fields we need to compute statement metrics. ([#22358](https://github.com/DataDog/integrations-core/pull/22358)) ([#22376](https://github.com/DataDog/integrations-core/pull/22376))

## 15.11.1 / 2025-12-16 / Agent 7.74.0

***Fixed***:

* Revert "Migrate MySQL to new schema collector" to avoid breaking schema collection on older versions of Mysql/MariaDB ([#22103](https://github.com/DataDog/integrations-core/pull/22103))

## 15.11.0 / 2025-11-26

***Added***:

* Migrate Mysql to a new schema collector, which provides improved performance in the Agent and allows the backend to handle larger schema collections ([#21729](https://github.com/DataDog/integrations-core/pull/21729))
* Add DBM Agent health events to MySQL, including basic initialization checks, unhandled errors, and missed collections ([#21867](https://github.com/DataDog/integrations-core/pull/21867))
* Upgrade base version for Postgres, MySQL, and SQLServer ([#21906](https://github.com/DataDog/integrations-core/pull/21906))

## 15.10.0 / 2025-10-31 / Agent 7.73.0

***Added***:

* Adds a new metric `mysql.performance.errors_raised` which reports back a monotonic count of errors from `performance_schema.events_errors_summary_global_by_error` table where available ([#21451](https://github.com/DataDog/integrations-core/pull/21451))
* Add additional context to the database_identifier configuration description. ([#21575](https://github.com/DataDog/integrations-core/pull/21575))

***Fixed***:

* Fix AWS RDS IAM authentication token expiration causing connection failures after token expires. ([#21507](https://github.com/DataDog/integrations-core/pull/21507))
* Fixes error messages captured when failing to collect explain plans in order to surface actionable detail ([#21693](https://github.com/DataDog/integrations-core/pull/21693))
* Filters out noisy `ER_NO_SYSTEM_TABLE_ACCESS` from the monitoring user which get triggered when querying `information_schema` tables ([#21740](https://github.com/DataDog/integrations-core/pull/21740))
* Fix collecting replication metrics and tags for multi-source replicas ([#21754](https://github.com/DataDog/integrations-core/pull/21754))

## 15.9.2 / 2025-10-08 / Agent 7.72.0

***Fixed***:

* Fixes `disable_innodb_metrics` being read from the wrong config layer ([#21591](https://github.com/DataDog/integrations-core/pull/21591))

## 15.9.1 / 2025-10-03

***Fixed***:

* Remove ddagenthostname from metrics for Postgres, MySQL, and SQLServer ([#21523](https://github.com/DataDog/integrations-core/pull/21523))
* Only query `performance_schema.prepared_statements_instances` on MySQL v5.7.4+ and MariaDB v10.5.2+ ([#21532](https://github.com/DataDog/integrations-core/pull/21532))

## 15.9.0 / 2025-10-02

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Add prepared statements support for query metrics ([#21425](https://github.com/DataDog/integrations-core/pull/21425))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

***Fixed***:

* Consolidate Mysql global variable lookups to a single query ([#21306](https://github.com/DataDog/integrations-core/pull/21306))
* Setting `disable_innodb_metrics` config option to `true` will now properly disable `mysql.innodb.deadlocks` metric collection ([#21421](https://github.com/DataDog/integrations-core/pull/21421))

## 15.8.1 / 2025-10-03 / Agent 7.71.1

***Fixed***:

* Remove ddagenthostname from metrics for Postgres, MySQL, and SQLServer ([#21523](https://github.com/DataDog/integrations-core/pull/21523))

## 15.8.0 / 2025-09-05 / Agent 7.71.0

***Added***:

* Update core tags with agent host name for DB integrations(postgres, mysql, sqlserver) ([#20991](https://github.com/DataDog/integrations-core/pull/20991))
* Enable collect_settings by default for DBM enabled integrations ([#21172](https://github.com/DataDog/integrations-core/pull/21172))
* Update dependencies ([#21217](https://github.com/DataDog/integrations-core/pull/21217))

***Fixed***:

* Fix innodb buffer pool utilization metrics collection for Aurora MySQL reader instances by ensuring `process_innodb_stats` runs even when `SHOW ENGINE INNODB STATUS` is skipped ([#21190](https://github.com/DataDog/integrations-core/pull/21190))
* Properly cleanup schema metadata memory references after all collection cycles ([#21198](https://github.com/DataDog/integrations-core/pull/21198))

## 15.7.3 / 2025-08-25 / Agent 7.70.0

***Fixed***:

* Change statement_rows to TTL cache to fix mysql memory leaks ([#21097](https://github.com/DataDog/integrations-core/pull/21097))

## 15.7.2 / 2025-08-07

***Fixed***:

* Fixed an issue where reading cardinality from `BTREE` indexes on `MEMORY` tables could raise an error. These indexes may not report cardinality due to a known MySQL bug ([#58520](https://bugs.mysql.com/bug.php?id=58520)). The value will now default to 0. ([#20759](https://github.com/DataDog/integrations-core/pull/20759))
* Moved logger instantiation in MySQL version compatibility check to the except block to only perform the costly call to `get_check_logger()` when outputting the warning log. ([#20833](https://github.com/DataDog/integrations-core/pull/20833))
* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 15.7.1 / 2025-07-21 / Agent 7.69.0

***Fixed***:

* Add deprecated `collect_schemas` option to `config.yaml.example`. This config option is deprecated in Agent 7.69.0 and will be removed in a future release. ([#20783](https://github.com/DataDog/integrations-core/pull/20783))

## 15.7.0 / 2025-07-10

***Added***:

* Update dependencies ([#20561](https://github.com/DataDog/integrations-core/pull/20561))
* Add new `collect_schemas` configuration options to replace deprecated `schemas_collection` options while maintaining backward compatibility. ([#20602](https://github.com/DataDog/integrations-core/pull/20602))

***Fixed***:

* Avoid querying `INFORMATION_SCHEMA.COLUMNS` in favor of a static version check ([#20514](https://github.com/DataDog/integrations-core/pull/20514))
* Fixes incorrect tag values when monitoring Percona Server. Previous tags on the database instance resource and metrics indicated dbms_flavor:mysql, but now indicate dbms_flavor:percona. This change issues a new query `SELECT @@version_comment` on startup. ([#20529](https://github.com/DataDog/integrations-core/pull/20529))
* Fixes missing mysql variables from database instances configured with templated names ([#20620](https://github.com/DataDog/integrations-core/pull/20620))
* Remove relative imports for non parent modules ([#20646](https://github.com/DataDog/integrations-core/pull/20646))
* Changes the binlog enabled check to a lightweight lockless query ([#20650](https://github.com/DataDog/integrations-core/pull/20650))
* Skip innodb stats check on Aurora reader instances ([#20696](https://github.com/DataDog/integrations-core/pull/20696))
* Switch table rows stats query from information_schema to performance_schema ([#20702](https://github.com/DataDog/integrations-core/pull/20702))

## 15.6.0 / 2025-06-12 / Agent 7.68.0

***Added***:

* Update dependencies ([#20399](https://github.com/DataDog/integrations-core/pull/20399)), ([#20470](https://github.com/DataDog/integrations-core/pull/20470))
* Update Mysql integration to use TagManager and fix missing dbms_flavor tags ([#20417](https://github.com/DataDog/integrations-core/pull/20417))
* Add server_uuid tag to mysql metrics and events ([#20446](https://github.com/DataDog/integrations-core/pull/20446))
* Add `cluster_uuid` and `replication_role` cluster identifier tags for mysql instances using traditional replication ([#20479](https://github.com/DataDog/integrations-core/pull/20479))

***Fixed***:

* Set lock_wait_timeout session variable lower in order to avoid stalling on acquiring metadata locks when explaining queries ([#20336](https://github.com/DataDog/integrations-core/pull/20336))

## 15.5.0 / 2025-05-15 / Agent 7.67.0

***Added***:

* Enable HA agent support for DBM integrations ([#20124](https://github.com/DataDog/integrations-core/pull/20124))
* Add support for IAM authentication with MySQL ([#20176](https://github.com/DataDog/integrations-core/pull/20176))
* Update dependencies ([#20215](https://github.com/DataDog/integrations-core/pull/20215))

***Fixed***:

* Make the pymysql connection ping() to reconnect for metadata collection. Sometimes, when a connection is held by pymysql for a long time without being used (such as during settings collection), the connection gets closed unexpectedly and attempting to re-use it will fail unless we validate that the connection is still valid. ([#20092](https://github.com/DataDog/integrations-core/pull/20092))
* Fix duplicate explain plan sampling on idle clients and incorrect event timestamp ([#20095](https://github.com/DataDog/integrations-core/pull/20095))
* Fixes incorrect replica counts when querying from performance_schema.threads ([#20172](https://github.com/DataDog/integrations-core/pull/20172))
* Check for performance_schema enabled automatically instead of requiring `replication_non_blocking_status` config option when retrieving replica counts ([#20198](https://github.com/DataDog/integrations-core/pull/20198))

## 15.4.0 / 2025-05-14 / Agent 7.66.0

***Added***:

* Add exclude_hostname option to specs ([#20259](https://github.com/DataDog/integrations-core/pull/20259))

## 15.3.1 / 2025-05-07

***Fixed***:

* Remove duplicate idle MySQL activity rows ([#20222](https://github.com/DataDog/integrations-core/pull/20222))

## 15.3.0 / 2025-04-22

***Added***:

* Print permission mySQL warning ([#20090](https://github.com/DataDog/integrations-core/pull/20090))

***Fixed***:

* Include database_instance for MySQL schema data ([#20089](https://github.com/DataDog/integrations-core/pull/20089))

## 15.2.0 / 2025-04-22

***Added***:

* Create exclude_hostname option for Postgres, MySQL, and SQLServer ([#20094](https://github.com/DataDog/integrations-core/pull/20094))

## 15.1.0 / 2025-04-18

***Added***:

* Added a new configuration option `database_identifier.template`. Use this template to specify the unique identifier for a database instance, separate from the underlying host.
  The `empty_default_hostname` configuration option is now respected and will omit the `host` tag from database instances when enabled. ([#19341](https://github.com/DataDog/integrations-core/pull/19341))

## 15.0.0 / 2025-04-17

***Changed***:

* Warning for missing explain_plan function ([#19908](https://github.com/DataDog/integrations-core/pull/19908))

***Added***:

* Update dependencies ([#19962](https://github.com/DataDog/integrations-core/pull/19962))
* Add blocking queries support for MySQL 8 ([#20008](https://github.com/DataDog/integrations-core/pull/20008))
* added configurable limit to index metric collection ([#20012](https://github.com/DataDog/integrations-core/pull/20012))
* Blocking queries for older MySQL 5.7 ([#20068](https://github.com/DataDog/integrations-core/pull/20068))
* Add blocking queries support for MariaDB ([#20074](https://github.com/DataDog/integrations-core/pull/20074))

***Fixed***:

* Fix Aurora replication role tags being appended instead of updated during failover events. ([#20048](https://github.com/DataDog/integrations-core/pull/20048))

## 14.8.0 / 2025-03-26

***Added***:

* Add schema collection configuration ([#19910](https://github.com/DataDog/integrations-core/pull/19910))

## 14.7.0 / 2025-03-19

***Added***:

* Update dependencies ([#19687](https://github.com/DataDog/integrations-core/pull/19687))
* Collect MySQL foreign key delete_rule and update_rule from INFORMATION_SCHEMA.REFERENTIAL_CONSTRAINTS.
  Note: On MariaDB 10.5+, REFERENCES privilege is required to access this information. ([#19797](https://github.com/DataDog/integrations-core/pull/19797))

## 14.6.0 / 2025-02-20 / Agent 7.64.0

***Added***:

* Update mysql schema data model ([#19472](https://github.com/DataDog/integrations-core/pull/19472))
* Update dependencies ([#19576](https://github.com/DataDog/integrations-core/pull/19576))

## 14.5.1 / 2025-02-13 / Agent 7.63.0

***Fixed***:

* Fix bug where `dbms_flavor` tag was repeatedly appended on each check run. ([#19598](https://github.com/DataDog/integrations-core/pull/19598))

## 14.5.0 / 2025-01-25

***Added***:

* Added an optional optimization to MySQL statement metrics collection to only query for queries that have run since the last check collection. ([#19321](https://github.com/DataDog/integrations-core/pull/19321))
* Emit index usage and index metrics from mysql integration ([#19383](https://github.com/DataDog/integrations-core/pull/19383))
  (Note: does not contain the`dmbs_flavor` fix from 14.4.1)

## 14.4.1 / 2025-02-13 / Agent 7.62.3

***Fixed***:

* Fix bug where `dbms_flavor` tag was repeatedly appended on each check run. ([#19598](https://github.com/DataDog/integrations-core/pull/19598))
  (Note: not included in 14.5.0)

## 14.4.0 / 2024-12-26 / Agent 7.62.0

***Added***:

* Add `mysql.performance.performance_schema_digest_lost`, the number of digest instances that could not be instrumented in the `events_statements_summary_by_digest` table. ([#19121](https://github.com/DataDog/integrations-core/pull/19121))

## 14.3.0 / 2024-11-28 / Agent 7.61.0

***Added***:

* Added the `dbms_flavor` tag to MySQL integration metrics and events to identify the database type. This tag indicates whether the database is MySQL or MariaDB. ([#18950](https://github.com/DataDog/integrations-core/pull/18950))
* Submit database_hostname with database instance and metrics for MySQL, Postgres, and SQLServer ([#18969](https://github.com/DataDog/integrations-core/pull/18969))

## 14.2.0 / 2024-11-06 / Agent 7.60.0

***Added***:

* Include port as part of database instance metadata for MySQL and Postgres ([#18966](https://github.com/DataDog/integrations-core/pull/18966))

## 14.1.0 / 2024-10-31

***Added***:

* [dbm] add service from integration configuration to dbm event payload ([#18846](https://github.com/DataDog/integrations-core/pull/18846))

***Fixed***:

* Fixed an incorrect warning when binary logs were disabled ([#18785](https://github.com/DataDog/integrations-core/pull/18785))
* Fix `mysql.innodb.mem_total` metric parsing from INNODB STATUS for MySQL version 5.7 and above. ([#18885](https://github.com/DataDog/integrations-core/pull/18885))
* Fixes missing innodb metrics collected from `SHOW ENGINE INNODB STATUS` output.
  - `mysql.innodb.history_list_length` for MySQL 5.6
  - `mysq..innodb.pending_log_writes` for MySQL 5.7
  - `mysql.innodb.pending_checkpoint_writes` for MySQL 5.7 ([#18904](https://github.com/DataDog/integrations-core/pull/18904))

## 14.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))
* Update the `propagate_agent_tags` setting. When set to `true`, the tags from the agent host are now added to the check's tags for all instances. ([#18400](https://github.com/DataDog/integrations-core/pull/18400))

***Fixed***:

* Fix a bug in MySQL 8.4 where `SHOW MASTER STATUS` would fail ([#18571](https://github.com/DataDog/integrations-core/pull/18571))

## 13.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Security***:

* Bump version of cryptography to 43.0.1 to address vulnerability ([#18656](https://github.com/DataDog/integrations-core/pull/18656))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 12.8.0 / 2024-09-05

***Added***:

* Update dependencies ([#18478](https://github.com/DataDog/integrations-core/pull/18478))

***Fixed***:

* Handles mysql azure flexible server warning bug ([#18450](https://github.com/DataDog/integrations-core/pull/18450))

## 12.7.0 / 2024-08-09 / Agent 7.57.0

***Added***:

* Adding databases (schemas) data collection to MySQL
  These data include information about the tables, their columns, indexes, foreign keys, and partitions. ([#17916](https://github.com/DataDog/integrations-core/pull/17916))
* Update dependencies ([#18187](https://github.com/DataDog/integrations-core/pull/18187))

***Fixed***:

* Fixed group replication metrics for MySQL version < 8.0.2 ([#18024](https://github.com/DataDog/integrations-core/pull/18024))

## 12.6.1 / 2024-07-24 / Agent 7.56.0

***Fixed***:

* Revert the default 10s mysql connection read_timeout ([#18097](https://github.com/DataDog/integrations-core/pull/18097))

## 12.6.0 / 2024-07-05

***Added***:

* Update dependencies ([#17817](https://github.com/DataDog/integrations-core/pull/17817))

***Fixed***:

* Fixed the MySQL integration to correctly catch and handle errors raised by the connection attempt ([#17872](https://github.com/DataDog/integrations-core/pull/17872))
* Fixed a bug in MySQL integration when trying to deconstruct None return ([#17873](https://github.com/DataDog/integrations-core/pull/17873))
* Fix metadata table source for MySQL 5.6 ([#17875](https://github.com/DataDog/integrations-core/pull/17875))

## 12.5.1 / 2024-06-11 / Agent 7.55.0

***Fixed***:

* Bump the `pymysql` version to 1.1.1 on Python 3 ([#17696](https://github.com/DataDog/integrations-core/pull/17696))

## 12.5.0 / 2024-05-31

***Added***:

* Update dependencies ([#17519](https://github.com/DataDog/integrations-core/pull/17519))

***Fixed***:

* Changing the mysql.innodb.lock_structs metric type to gauge ([#17452](https://github.com/DataDog/integrations-core/pull/17452))
* Fix tag propagation of aurora `replication_role` tag. Prior to this change, the replication_role tag was not added as a host tag for mysql aurora instances. ([#17555](https://github.com/DataDog/integrations-core/pull/17555))

## 12.4.1 / 2024-06-11 / Agent 7.54.1

***Fixed***:

* Bump the `pymysql` version to 1.1.1 on Python 3 ([#17696](https://github.com/DataDog/integrations-core/pull/17696))

## 12.4.0 / 2024-04-26 / Agent 7.54.0

***Added***:

* Update dependencies ([#17319](https://github.com/DataDog/integrations-core/pull/17319))

## 12.3.0 / 2024-03-22 / Agent 7.53.0

***Added***:

* Adding a deadlock metric to MySQL databases. ([#16904](https://github.com/DataDog/integrations-core/pull/16904))
* Update custom_queries configuration to support optional collection_interval ([#16957](https://github.com/DataDog/integrations-core/pull/16957))
* Add read_timeout (default to 10s) for reading from the connection in seconds ([#16988](https://github.com/DataDog/integrations-core/pull/16988))
* Tag MySQL integration queries with service:datadog-agent ([#17158](https://github.com/DataDog/integrations-core/pull/17158))

***Fixed***:

* Exclude events_statements_cpu when checking enabled events_statements consumers ([#16924](https://github.com/DataDog/integrations-core/pull/16924))
* Proper handle events_statements_* timer_end overflow ([#16936](https://github.com/DataDog/integrations-core/pull/16936))
* Explicitly activate autocommit mode for monitoring connections ([#17002](https://github.com/DataDog/integrations-core/pull/17002))
* Use digest_text to compute query signature for collected activities ([#17029](https://github.com/DataDog/integrations-core/pull/17029))
* Update the configuration to include the `metric_prefix` option ([#17065](https://github.com/DataDog/integrations-core/pull/17065))

## 12.2.0 / 2024-03-07 / Agent 7.52.0

***Security***:

* Bump cryptography to 42.0.5 ([#17054](https://github.com/DataDog/integrations-core/pull/17054))

## 12.1.0 / 2024-02-16

***Added***:

* DBM integrations now defaulted to use new go-sqllexer pkg to obfuscate sql statements ([#16681](https://github.com/DataDog/integrations-core/pull/16681))

***Fixed***:

* Check performance_schema, userstat and events_wait_current status on every check run. Fixes warning "Query Activity and Wait Event Collection not Enabled" on database restart. ([#16669](https://github.com/DataDog/integrations-core/pull/16669))

## 12.0.0 / 2024-01-05 / Agent 7.51.0

***Changed***:

* Always use the database instance's resolved hostname for metrics regardless of how dbm and disable_generic_tags is set. For non-dbm customers or users of disable_generic_tags, this change will result in the host tag having a different value than before. It is possible that dashboards and monitors using the integration's metrics will need to be updated if they relied on the faulty host tagging. ([#16201](https://github.com/DataDog/integrations-core/pull/16201))
* require python 3 for mysql integration ([#16368](https://github.com/DataDog/integrations-core/pull/16368))

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))
* Update dependencies ([#16394](https://github.com/DataDog/integrations-core/pull/16394)), ([#16448](https://github.com/DataDog/integrations-core/pull/16448))
* add new obfuscator options to customize SQL obfuscation and normaliza… ([#16429](https://github.com/DataDog/integrations-core/pull/16429))

***Fixed***:

* Revert "report sql obfuscation error count (#15990)" ([#16439](https://github.com/DataDog/integrations-core/pull/16439))
* use single quotes in activity query to fix char set issue ([#16454](https://github.com/DataDog/integrations-core/pull/16454))

## 11.4.1 / 2023-12-04 / Agent 7.50.0

***Fixed***:

* Bump the cryptography version to 41.0.6 ([#16322](https://github.com/DataDog/integrations-core/pull/16322))

## 11.4.0 / 2023-11-10

***Added***:

* * Add obfuscation_mode config option to allow enabling obfuscation with go-sqllexer ([#16126](https://github.com/DataDog/integrations-core/pull/16126)) ([#16126](https://github.com/DataDog/integrations-core/pull/16126))
* Updated dependencies. ([#16154](https://github.com/DataDog/integrations-core/pull/16154))

## 11.3.0 / 2023-10-26

***Added***:

* Add support for reporting SQL obfuscation errors ([#15990](https://github.com/DataDog/integrations-core/pull/15990))
* Emit MySQL metrics queries operation time ([#16065](https://github.com/DataDog/integrations-core/pull/16065))

***Fixed***:

* Bump the `pymysql` version to 1.1.0 on Python 3 ([#16042](https://github.com/DataDog/integrations-core/pull/16042))
* Bump the `cryptography` version to 41.0.5 ([#16083](https://github.com/DataDog/integrations-core/pull/16083))

## 11.2.0 / 2023-09-29

***Added***:

* Update Cryptography to 41.0.4 ([#15922](https://github.com/DataDog/integrations-core/pull/15922))
* Add `wsrep_local_{recv,send}_queue` instant metric ([#15841](https://github.com/DataDog/integrations-core/pull/15841)) Thanks [frivoire](https://github.com/frivoire).

## 11.1.0 / 2023-08-18 / Agent 7.48.0

***Added***:

* Add support for sending `database_instance` metadata ([#15524](https://github.com/DataDog/integrations-core/pull/15524))

***Fixed***:

* Bump cryptography to 41.0.3 ([#15517](https://github.com/DataDog/integrations-core/pull/15517))

## 11.0.0 / 2023-08-10

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Add support for ingesting mysql config settings ([#15498](https://github.com/DataDog/integrations-core/pull/15498))
* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 10.3.0 / 2023-07-10 / Agent 7.47.0

***Added***:

* Bump dependencies for Agent 7.47 ([#15145](https://github.com/DataDog/integrations-core/pull/15145))
* Make cancel() synchronous in DBMAsyncJob ([#14717](https://github.com/DataDog/integrations-core/pull/14717))

***Fixed***:

* Move cancel waiting logic to test functions for DBMAsyncJob  ([#14773](https://github.com/DataDog/integrations-core/pull/14773))
* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 10.2.2 / 2023-05-26 / Agent 7.46.0

***Fixed***:

* mysql: don't overwrite table size metrics with sys table size metrics ([#14612](https://github.com/DataDog/integrations-core/pull/14612))
* Rename azure.name configuration key to azure.fully_qualified_domain_name ([#14534](https://github.com/DataDog/integrations-core/pull/14534))
* mysql: fix tracking references to self.check ([#14419](https://github.com/DataDog/integrations-core/pull/14419)) Thanks [asenci](https://github.com/asenci).

## 10.2.1 / 2023-04-21 / Agent 7.45.0

***Fixed***:

* Fix resources not sent on service check metrics ([#14422](https://github.com/DataDog/integrations-core/pull/14422))

## 10.2.0 / 2023-04-14

***Added***:

* Send resource_type/name for mysql integration metrics ([#14333](https://github.com/DataDog/integrations-core/pull/14333))
* Add cloud_metadata to DBM event payloads ([#14312](https://github.com/DataDog/integrations-core/pull/14312))
* Update dependencies ([#14357](https://github.com/DataDog/integrations-core/pull/14357))

***Fixed***:

* Fix MariaDB InnoDB pending flush metric parsing ([#13658](https://github.com/DataDog/integrations-core/pull/13658)) Thanks [Jack97](https://github.com/Jack97).
* Set self._check instance variables to make tracking work ([#14146](https://github.com/DataDog/integrations-core/pull/14146))

## 10.1.0 / 2023-03-03 / Agent 7.44.0

***Added***:

* Add resolved_hostname to metadata ([#14092](https://github.com/DataDog/integrations-core/pull/14092))

## 10.0.0 / 2023-01-20 / Agent 7.43.0

***Changed***:

* Do not create a temporary table for MySQL sampling ([#13561](https://github.com/DataDog/integrations-core/pull/13561))

***Added***:

* Add deprecation notice for `extra_performance_metrics` option ([#13273](https://github.com/DataDog/integrations-core/pull/13273))

***Fixed***:

* Update dependencies ([#13726](https://github.com/DataDog/integrations-core/pull/13726))

## 9.0.1 / 2022-12-09 / Agent 7.42.0

***Fixed***:

* Update dependencies ([#13478](https://github.com/DataDog/integrations-core/pull/13478))
* Update cryptography dependency ([#13367](https://github.com/DataDog/integrations-core/pull/13367))

## 9.0.0 / 2022-10-28 / Agent 7.41.0

***Removed***:

* Remove mysql tag truncation for metrics ([#13212](https://github.com/DataDog/integrations-core/pull/13212))
* Remove socket information from the activity query ([#13196](https://github.com/DataDog/integrations-core/pull/13196))

***Added***:

* Add Agent settings to log original unobfuscated strings ([#12941](https://github.com/DataDog/integrations-core/pull/12941))

***Fixed***:

* Fix non-specific troubleshooting link on explain_plan_procedure_missing configuration error ([#13215](https://github.com/DataDog/integrations-core/pull/13215))
* Fix check failing when missing unnecessary SELECT grant on perf schema ([#13008](https://github.com/DataDog/integrations-core/pull/13008))

## 8.5.1 / 2022-09-16 / Agent 7.40.0

***Fixed***:

* Bumps base check requirement to v25.4.0 ([#12733](https://github.com/DataDog/integrations-core/pull/12733))

## 8.5.0 / 2022-08-05 / Agent 7.39.0

***Added***:

* Add MySQL user connections metric ([#12657](https://github.com/DataDog/integrations-core/pull/12657))

***Fixed***:

* Dependency updates ([#12653](https://github.com/DataDog/integrations-core/pull/12653))
* Pin `pymysql` to `0.10.1` ([#12612](https://github.com/DataDog/integrations-core/pull/12612))

## 8.4.1 / 2022-07-08 / Agent 7.38.0

***Fixed***:

* Fix bug where mysql table row stats were not being collected ([#12472](https://github.com/DataDog/integrations-core/pull/12472))

## 8.4.0 / 2022-06-27

***Added***:

* Add new metric for tables rows stats ([#11043](https://github.com/DataDog/integrations-core/pull/11043)) Thanks [aymeric-ledizes](https://github.com/aymeric-ledizes).

***Fixed***:

* Fix rows with empty SQL text in DBM Activity Query ([#12393](https://github.com/DataDog/integrations-core/pull/12393))
* Stop query activity collection due to misconfiguration ([#12343](https://github.com/DataDog/integrations-core/pull/12343))
* Fix race conditions when running many instances of the Agent ([#12342](https://github.com/DataDog/integrations-core/pull/12342))
* Revert mysql.net.connections metric type ([#12088](https://github.com/DataDog/integrations-core/pull/12088))

## 8.3.2 / 2022-06-08

***Fixed***:

* Fix race conditions when running many instances of the Agent ([#12342](https://github.com/DataDog/integrations-core/pull/12342))

## 8.3.1 / 2022-05-27

***Fixed***:

* Revert mysql.net.connections metric type ([#12088](https://github.com/DataDog/integrations-core/pull/12088))

## 8.3.0 / 2022-05-15

***Added***:

* Add option to keep aliases in mysql (`keep_sql_alias`) ([#12018](https://github.com/DataDog/integrations-core/pull/12018))
* Add support to ingest cloud_metadata for DBM host linking ([#11988](https://github.com/DataDog/integrations-core/pull/11988))
* Add query_truncated field on activity rows ([#11886](https://github.com/DataDog/integrations-core/pull/11886))

***Fixed***:

* Fix uncommented parent options ([#12013](https://github.com/DataDog/integrations-core/pull/12013))

## 8.2.3 / 2022-05-26 / Agent 7.36.1

***Fixed***:

* Revert mysql.net.connections metric type ([#12088](https://github.com/DataDog/integrations-core/pull/12088))

## 8.2.2 / 2022-04-20 / Agent 7.36.0

***Fixed***:

* Fix activity host reporting ([#11854](https://github.com/DataDog/integrations-core/pull/11854))

## 8.2.1 / 2022-04-14

***Fixed***:

* Update base version ([#11825](https://github.com/DataDog/integrations-core/pull/11825))

## 8.2.0 / 2022-04-05

***Added***:

* Add MySQL Active Sessions ([#11709](https://github.com/DataDog/integrations-core/pull/11709))
* Adds check_hostname parameter To MySQL ([#11713](https://github.com/DataDog/integrations-core/pull/11713))
* Upgrade dependencies ([#11726](https://github.com/DataDog/integrations-core/pull/11726))
* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))
* Include SQL metadata in FQT ([#11644](https://github.com/DataDog/integrations-core/pull/11644))
* Enable SQL metadata collection by default ([#11604](https://github.com/DataDog/integrations-core/pull/11604))

## 8.1.0 / 2022-02-19 / Agent 7.35.0

***Added***:

* Add `pyproject.toml` file ([#11400](https://github.com/DataDog/integrations-core/pull/11400))
* Add new metric for tables size ([#10674](https://github.com/DataDog/integrations-core/pull/10674)) Thanks [aymeric-ledizes](https://github.com/aymeric-ledizes).
* Report known mysql database configuration errors as warnings ([#11221](https://github.com/DataDog/integrations-core/pull/11221))
* Add prepared_stmt_count metrics to mysql integration ([#11155](https://github.com/DataDog/integrations-core/pull/11155))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))
* Fix only_custom_queries configuration not honored ([#11506](https://github.com/DataDog/integrations-core/pull/11506))
* Remove unused `metric_prefix` in init_config ([#11464](https://github.com/DataDog/integrations-core/pull/11464))
* Update base version ([#11288](https://github.com/DataDog/integrations-core/pull/11288))
* Fix license header dates in autogenerated files ([#11187](https://github.com/DataDog/integrations-core/pull/11187))

## 8.0.3 / 2022-02-03 / Agent 7.34.0

***Fixed***:

* Update base version ([#11288](https://github.com/DataDog/integrations-core/pull/11288))

## 8.0.2 / 2022-01-21

***Fixed***:

* Fix license header dates in autogenerated files ([#11187](https://github.com/DataDog/integrations-core/pull/11187))

## 8.0.1 / 2022-01-13

***Fixed***:

* Update base version ([#11117](https://github.com/DataDog/integrations-core/pull/11117))

## 8.0.0 / 2022-01-08

***Changed***:

* Add `server` default group for all monitor special cases ([#10976](https://github.com/DataDog/integrations-core/pull/10976))

***Added***:

* Add statement metadata to events and metrics payload ([#10880](https://github.com/DataDog/integrations-core/pull/10880))
* Add the option to set a reported hostname (MySQL) ([#10687](https://github.com/DataDog/integrations-core/pull/10687))
* Add mysql_version and mysql_flavor to dbm query metrics payloads ([#10915](https://github.com/DataDog/integrations-core/pull/10915))
* Add more galera metrics ([#10675](https://github.com/DataDog/integrations-core/pull/10675)) Thanks [aymeric-ledizes](https://github.com/aymeric-ledizes).
* Add support for group replication ([#10649](https://github.com/DataDog/integrations-core/pull/10649))

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))
* Fix mysql query metric collection not recovering after database restarts ([#10811](https://github.com/DataDog/integrations-core/pull/10811))
* Bump cachetools ([#10742](https://github.com/DataDog/integrations-core/pull/10742))

## 7.0.1 / 2021-11-19 / Agent 7.33.0

***Fixed***:

* Set correct default values and handle redundant values for additional_variable and additional_status ([#10652](https://github.com/DataDog/integrations-core/pull/10652))

## 7.0.0 / 2021-11-13

***Changed***:

* Enable `extra_status_metrics` and `replication` metrics by default when DBM is enabled ([#10541](https://github.com/DataDog/integrations-core/pull/10541))

***Added***:

* Collect additional statuses and variables ([#10573](https://github.com/DataDog/integrations-core/pull/10573)) Thanks [notemusic110](https://github.com/notemusic110).

## 6.1.1 / 2021-10-26 / Agent 7.32.0

***Fixed***:

* Upgrade datadog checks base to 23.1.5 ([#10467](https://github.com/DataDog/integrations-core/pull/10467))

## 6.1.0 / 2021-10-04

***Added***:

* Sync configs with new option and bump base requirement ([#10315](https://github.com/DataDog/integrations-core/pull/10315))
* Update dependencies ([#10228](https://github.com/DataDog/integrations-core/pull/10228))
* disable generic tags in mysql ([#10167](https://github.com/DataDog/integrations-core/pull/10167))
* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

***Fixed***:

* Add server as generic tag ([#10100](https://github.com/DataDog/integrations-core/pull/10100))
* Avoid re-explaining queries that cannot be explained ([#9989](https://github.com/DataDog/integrations-core/pull/9989))

## 6.0.0 / 2021-08-22 / Agent 7.31.0

***Changed***:

* Update mysql obfuscator options config ([#9885](https://github.com/DataDog/integrations-core/pull/9885))
* Send the correct hostname with metrics when DBM is enabled ([#9878](https://github.com/DataDog/integrations-core/pull/9878))

***Added***:

* Add agent version to mysql database monitoring payloads ([#9916](https://github.com/DataDog/integrations-core/pull/9916))
* Add fetching of null row in events_statements_by_digest ([#9892](https://github.com/DataDog/integrations-core/pull/9892))
* Use `display_default` as a fallback for `default` when validating config models ([#9739](https://github.com/DataDog/integrations-core/pull/9739))

## 5.0.4 / 2021-07-22 / Agent 7.30.0

***Fixed***:

* Properly allow deprecated required config ([#9750](https://github.com/DataDog/integrations-core/pull/9750))
* Bump `datadog-checks-base` version requirement ([#9718](https://github.com/DataDog/integrations-core/pull/9718))

## 5.0.3 / 2021-07-16

***Fixed***:

* Support old executable names ([#9716](https://github.com/DataDog/integrations-core/pull/9716))

## 5.0.2 / 2021-07-15

***Fixed***:

* fix incorrect `min_collection_interval` on DBM metrics payload ([#9695](https://github.com/DataDog/integrations-core/pull/9695))

## 5.0.1 / 2021-07-13

***Fixed***:

* Fix obfuscator options being converted into bytes rather than string ([#9676](https://github.com/DataDog/integrations-core/pull/9676))

## 5.0.0 / 2021-07-12

***Changed***:

* Change DBM `statement` config keys and metric terminology to `query` ([#9661](https://github.com/DataDog/integrations-core/pull/9661))
* remove execution plan cost extraction ([#9631](https://github.com/DataDog/integrations-core/pull/9631))
* decouple DBM query metrics interval from check run interval ([#9658](https://github.com/DataDog/integrations-core/pull/9658))
* DBM statement_samples enabled by default, rename DBM-enabled key ([#9619](https://github.com/DataDog/integrations-core/pull/9619))

***Added***:

* Add DBM SQL obfuscator options ([#9639](https://github.com/DataDog/integrations-core/pull/9639))
* Add truncated statement indicator to mysql query sample events ([#9620](https://github.com/DataDog/integrations-core/pull/9620))

***Fixed***:

* Bump base package dependency ([#9666](https://github.com/DataDog/integrations-core/pull/9666))

## 4.1.0 / 2021-06-30

***Added***:

* Provide a reason for not having an execution plan (MySQL) ([#9569](https://github.com/DataDog/integrations-core/pull/9569))

***Fixed***:

* Look for mariadbd process for MariaDB 10.5+ ([#9543](https://github.com/DataDog/integrations-core/pull/9543))
* Fix insufficient rate limiting of statement samples  ([#9585](https://github.com/DataDog/integrations-core/pull/9585))

## 4.0.3 / 2021-06-08 / Agent 7.29.0

***Fixed***:

* Enable autocommit on all connections ([#9476](https://github.com/DataDog/integrations-core/pull/9476))

## 4.0.2 / 2021-06-07

***Fixed***:

* Fix missing replication_role tag on DBM metrics & events ([#9486](https://github.com/DataDog/integrations-core/pull/9486))

## 4.0.1 / 2021-06-01

***Fixed***:

* Bump minimum base package requirement ([#9449](https://github.com/DataDog/integrations-core/pull/9449))

## 4.0.0 / 2021-05-28

***Removed***:

* Remove unused query metric limit configuration ([#9376](https://github.com/DataDog/integrations-core/pull/9376))

***Changed***:

* Send database monitoring "full query text" events ([#9397](https://github.com/DataDog/integrations-core/pull/9397))
* Remove `service` event facet ([#9275](https://github.com/DataDog/integrations-core/pull/9275))
* Send database monitoring query metrics to new intake ([#9223](https://github.com/DataDog/integrations-core/pull/9223))

***Added***:

* Adds a `replication_role` tag to metrics emitted from AWS Aurora instances ([#8282](https://github.com/DataDog/integrations-core/pull/8282))

***Fixed***:

* Fix potential erroneous mysql statement metrics on duplicate queries ([#9253](https://github.com/DataDog/integrations-core/pull/9253))

## 3.0.1 / 2021-04-27 / Agent 7.28.0

***Fixed***:

* Account for name change in replica metrics ([#9230](https://github.com/DataDog/integrations-core/pull/9230))

## 3.0.0 / 2021-04-19

***Changed***:

* Submit DBM query samples via new aggregator API ([#9045](https://github.com/DataDog/integrations-core/pull/9045))

***Added***:

* Add runtime configuration validation ([#8958](https://github.com/DataDog/integrations-core/pull/8958))
* Upgrade cryptography to 3.4.6 on Python 3 ([#8764](https://github.com/DataDog/integrations-core/pull/8764))
* Add replication_mode tag to replication service check ([#8753](https://github.com/DataDog/integrations-core/pull/8753))

## 2.3.0 / 2021-03-07 / Agent 7.27.0

***Security***:

* Upgrade cryptography python package ([#8611](https://github.com/DataDog/integrations-core/pull/8611))

***Added***:

* Collect mysql statement samples & execution plans  ([#8629](https://github.com/DataDog/integrations-core/pull/8629))
* Apply default limits to MySQL statement summaries ([#8646](https://github.com/DataDog/integrations-core/pull/8646))

***Fixed***:

* Rename config spec example consumer option `default` to `display_default` ([#8593](https://github.com/DataDog/integrations-core/pull/8593))
* Support newer queries ([#8402](https://github.com/DataDog/integrations-core/pull/8402))
* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 2.2.1 / 2021-01-29 / Agent 7.26.0

***Fixed***:

* Fix condition for replication status ([#8475](https://github.com/DataDog/integrations-core/pull/8475))

## 2.2.0 / 2021-01-28

***Security***:

* Upgrade cryptography python package ([#8476](https://github.com/DataDog/integrations-core/pull/8476))

## 2.1.3 / 2021-01-25

***Fixed***:

* Simplify replication status check ([#8401](https://github.com/DataDog/integrations-core/pull/8401))
* Refactor replica metrics and add some debug lines ([#8380](https://github.com/DataDog/integrations-core/pull/8380))
* Tighten condition for mysql.replication.slave_running ([#8381](https://github.com/DataDog/integrations-core/pull/8381))

## 2.1.2 / 2020-11-17 / Agent 7.25.0

***Fixed***:

* Add debug log line for replication status ([#8040](https://github.com/DataDog/integrations-core/pull/8040))

## 2.1.1 / 2020-11-10 / Agent 7.24.0

***Fixed***:

* Change `deep_database_monitoring` language from BETA to ALPHA ([#7948](https://github.com/DataDog/integrations-core/pull/7948))
* Fix configuration typo ([#7911](https://github.com/DataDog/integrations-core/pull/7911))

## 2.1.0 / 2020-10-31

***Security***:

* Upgrade `cryptography` dependency ([#7869](https://github.com/DataDog/integrations-core/pull/7869))

***Added***:

* Support MySQL statement-level metrics for deep database monitoring ([#7851](https://github.com/DataDog/integrations-core/pull/7851))
* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

***Fixed***:

* Fix config spec default values ([#7687](https://github.com/DataDog/integrations-core/pull/7687))

## 2.0.3 / 2020-09-21 / Agent 7.23.0

***Fixed***:

* Use database config template in existing specs ([#7548](https://github.com/DataDog/integrations-core/pull/7548))
* Do not render null defaults for config spec example consumer ([#7503](https://github.com/DataDog/integrations-core/pull/7503))
* Fix style for the latest release of Black ([#7438](https://github.com/DataDog/integrations-core/pull/7438))

## 2.0.2 / 2020-08-25

***Fixed***:

* Parse byte string versions ([#7425](https://github.com/DataDog/integrations-core/pull/7425))

## 2.0.1 / 2020-08-14 / Agent 7.22.0

***Fixed***:

* Update config spec default values ([#7340](https://github.com/DataDog/integrations-core/pull/7340))

## 2.0.0 / 2020-08-10

***Changed***:

* Fix mysql metric for innodb row lock time ([#7289](https://github.com/DataDog/integrations-core/pull/7289)) Thanks [sayap](https://github.com/sayap).

***Added***:

* Send more useful metrics for wsrep flow control ([#7316](https://github.com/DataDog/integrations-core/pull/7316)) Thanks [sayap](https://github.com/sayap).
* Add ability to specify which charset to use when connecting to mysql ([#7216](https://github.com/DataDog/integrations-core/pull/7216))

***Fixed***:

* Update logs config service field to optional ([#7209](https://github.com/DataDog/integrations-core/pull/7209))
* Refactor connection, improve documentation ([#7204](https://github.com/DataDog/integrations-core/pull/7204))
* Extract version utils ([#7198](https://github.com/DataDog/integrations-core/pull/7198))
* Split config out ([#7195](https://github.com/DataDog/integrations-core/pull/7195))

## 1.15.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Catch unicode error ([#6947](https://github.com/DataDog/integrations-core/pull/6947))

***Fixed***:

* Add config spec ([#6908](https://github.com/DataDog/integrations-core/pull/6908))

## 1.14.0 / 2020-06-03

***Added***:

* Add custom queries ([#6776](https://github.com/DataDog/integrations-core/pull/6776))

## 1.13.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.12.1 / 2020-04-04 / Agent 7.19.0

***Fixed***:

* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))

## 1.12.0 / 2020-01-13 / Agent 7.17.0

***Added***:

* Use lazy logging format ([#5398](https://github.com/DataDog/integrations-core/pull/5398))
* Use lazy logging format ([#5377](https://github.com/DataDog/integrations-core/pull/5377))

## 1.11.0 / 2019-12-20

***Added***:

* Document log_processing_rules for MySQL slow query logs ([#5237](https://github.com/DataDog/integrations-core/pull/5237))

***Fixed***:

* Fix formatting and typos in the MySQL documentation ([#5238](https://github.com/DataDog/integrations-core/pull/5238))
* Improve perf (minor) by only defining metadata namedtuple once ([#5138](https://github.com/DataDog/integrations-core/pull/5138))

## 1.10.0 / 2019-12-02 / Agent 7.16.0

***Added***:

* Upgrade cryptography to 2.8 ([#5047](https://github.com/DataDog/integrations-core/pull/5047))
* Submit version metadata ([#4814](https://github.com/DataDog/integrations-core/pull/4814))

***Fixed***:

* Fix TypeError in schema size check ([#5043](https://github.com/DataDog/integrations-core/pull/5043)) Thanks [rayatbuzzfeed](https://github.com/rayatbuzzfeed).

## 1.9.1 / 2019-10-11 / Agent 6.15.0

***Fixed***:

* Fix typo in logs (Instace -> Instance) ([#4715](https://github.com/DataDog/integrations-core/pull/4715)) Thanks [ajacoutot](https://github.com/ajacoutot).

## 1.9.0 / 2019-07-04 / Agent 6.13.0

***Added***:

* Update cryptography version ([#4000](https://github.com/DataDog/integrations-core/pull/4000))

## 1.8.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Adhere to code style ([#3541](https://github.com/DataDog/integrations-core/pull/3541))

## 1.7.0 / 2019-02-27 / Agent 6.10.0

***Added***:

* Remove Encrypted column from results ([#3174](https://github.com/DataDog/integrations-core/pull/3174))

## 1.6.0 / 2019-02-18

***Added***:

* Finish Python 3 Support ([#2948](https://github.com/DataDog/integrations-core/pull/2948))

## 1.5.0 / 2018-11-30 / Agent 6.8.0

***Added***:

* Support Python 3 ([#2630](https://github.com/DataDog/integrations-core/pull/2630))

***Fixed***:

* Use raw string literals when \ is present ([#2465](https://github.com/DataDog/integrations-core/pull/2465))

## 1.4.0 / 2018-09-04 / Agent 6.5.0

***Added***:

* Add channel tag to replica metrics ([#1753](https://github.com/DataDog/integrations-core/pull/1753))

***Fixed***:

* Make sure all checks' versions are exposed ([#1945](https://github.com/DataDog/integrations-core/pull/1945))
* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 1.3.0 / 2018-06-13

***Added***:

* Make the max custom queries configurable in the yaml file ([#1713](https://github.com/DataDog/integrations-core/pull/1713))

### 1.2.1 / 2018-05-31

***Fixed***:

* Fix replication data extraction when replication channel is set ([#1639](https://github.com/DataDog/integrations-core/pull/1639))
* Fix error while fetching mysql pid from psutil  ([#1620](https://github.com/DataDog/integrations-core/pull/1620))

## 1.2.0 / 2018-05-11

***Added***:

* Add custom tag support to service checks.

***Fixed***:

* reports slave_service check as `CRITICAL` if `Slave_running` global variable is OFF.

## 1.1.3 / 2018-03-23

***Changed***:

* Bump the pymysql version from 0.6.6 to 0.8.0

***Fixed***:

* Fixes the buffer pool metric to return the aggregated values

## 1.1.2 / 2018-02-13

***Added***:

* Adding configuration for log collection in `conf.yaml`

## 1.1.1 / 2018-02-13

***Fixed***:

* Changes default value of `connect_timeout` to 10 ([#1020](https://github)com/DataDog/integrations-core/issues/1020)

## 1.1.0 / 2018-01-10

***Added***:

* Add support for multi-source replication in both MariaDB and MySQL
* tag `mysql.replication.*` metrics with the replication channel name

## 1.0.5 / 2017-11-21

***Fixed***:

* Fixes [#783](https://github.com/DataDog/integrations-core/issues/783)

## 1.0.4 / 2017-08-28

***Fixed***:

* Add new innodb aio read/write format and prevent future crashes from new format ([#660](https://github)com/DataDog/integrations-core/issues/660)
* Fix bug when options dict is empty ([#637](https://github)com/DataDog/integrations-core/issues/637)
* Fix slow query check for 95th us percentile ([#586](https://github.com/DataDog/integrations-core/issues/586), thanks [@EdwardMcConnell](https://github)com/EdwardMcConnell)

## 1.0.3 / 2017-05-11

***Fixed***:

* MySQL: Fix replication service check for <5.6 ([#394](https://github)com/DataDog/integrations-core/issues/394)

## 1.0.2 / 2017-04-24

***Fixed***:

* MySQL: Fix for replication service check ([#329](https://github)com/DataDog/integrations-core/issues/329)

## 1.0.1 / 2017-03-23

***Fixed***:

* MySQL: Allow for configurable collection of replica statuses ([#288](https://github)com/DataDog/integrations-core/issues/288)
* MySQL: Slaves_connected should be a gauge ([#291](https://github)com/DataDog/integrations-core/issues/291)

## 1.0.0 / 2017-03-23

***Added***:

* adds mysql integration.
