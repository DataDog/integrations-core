# CHANGELOG - ClickHouse

<!-- towncrier release notes start -->

## 7.3.3 / 2026-12-22

***Fixed***:

* Strip a `FORMAT` clause that precedes a trailing `SETTINGS` clause before running `EXPLAIN`, so DBM can collect plans for those queries. ([#26330](https://github.com/DataDog/integrations-core/pull/26330))

## 7.3.2 / 2026-10-29 / Agent 7.86.0

***Fixed***:

* Send the `database_instance` metadata event before metric queries run, so a failing query no longer suppresses it. ([#25530](https://github.com/DataDog/integrations-core/pull/25530))
* Declare the accepted values of `compression` in the configuration spec. ([#25603](https://github.com/DataDog/integrations-core/pull/25603))
* Exclude internal resource tags from the `database_instance` metadata payload. ([#25692](https://github.com/DataDog/integrations-core/pull/25692))

## 7.3.1 / 2026-10-01 / Agent 7.85.0

***Fixed***:

* Log query sample obfuscation failures with repr so an embedded null cannot crash the job. ([#25344](https://github.com/DataDog/integrations-core/pull/25344))

## 7.3.0 / 2026-09-02 / Agent 7.84.0

***Added***:

* Add ClickHouse 26.3 support ([#24302](https://github.com/DataDog/integrations-core/pull/24302))
* Update dependencies ([#24817](https://github.com/DataDog/integrations-core/pull/24817))
* Add the hosting type, the connection mode and the cluster node inventory to the ``database_instance`` metadata payload. ([#24889](https://github.com/DataDog/integrations-core/pull/24889))

***Fixed***:

* Add MarkCacheBytes to SystemMetrics query mapping for ClickHouse 25.x+ compatibility, where the metric was moved from system.asynchronous_metrics to system.metrics. ([#23677](https://github.com/DataDog/integrations-core/pull/23677))
* Fix a crash on Altinity FIPS builds whose version string includes a non-numeric suffix (e.g. ``25.3.8.30001.altinityfips``). ([#24807](https://github.com/DataDog/integrations-core/pull/24807))
* Fixes a duplicate query for Clickhouse server version. ([#24916](https://github.com/DataDog/integrations-core/pull/24916))
* Fan out over the cluster the instance actually belongs to in single endpoint mode, instead of assuming it is named ``default``, and read local system tables when no cluster can be resolved. ([#24920](https://github.com/DataDog/integrations-core/pull/24920))
* Manage the DBM async jobs through the ``DatabaseCheck`` registry. ([#24934](https://github.com/DataDog/integrations-core/pull/24934))
* Cache the Agent version instead of resolving it for every payload. ([#25024](https://github.com/DataDog/integrations-core/pull/25024))

## 7.2.1 / 2026-09-10 / Agent 7.83.2

***Fixed***:

* Fix a crash on Altinity FIPS builds whose version string includes a non-numeric suffix (e.g. ``25.3.8.30001.altinityfips``). ([#24807](https://github.com/DataDog/integrations-core/pull/24807))

## 7.2.0 / 2026-08-05 / Agent 7.83.0

***Added***:

* Update dependencies ([#24321](https://github.com/DataDog/integrations-core/pull/24321))
* Add async insert buffer snapshot collection for DBM, piggybacked into the query samples job. ([#24517](https://github.com/DataDog/integrations-core/pull/24517))
* Add collection of asynchronous insert flush health from ``system.asynchronous_insert_log`` for DBM. ([#24549](https://github.com/DataDog/integrations-core/pull/24549))
* Add ClickHouse node-level data across DBM checks: a `server_node` field on query metrics, node identity on query samples, completions, and errors (`@clickhouse.clickhouse_node`), and a `clickhouse_node` tag on parts/merges and view-refresh metrics. ([#24633](https://github.com/DataDog/integrations-core/pull/24633))
* Add a `clickhouse_cluster` tag to ClickHouse DBM metrics and events. ([#24711](https://github.com/DataDog/integrations-core/pull/24711))
* Add a `hosting_type` tag identifying whether the ClickHouse instance is ClickHouse Cloud or self-hosted. ([#24736](https://github.com/DataDog/integrations-core/pull/24736))

***Fixed***:

* Collect standard system table metrics per node via clusterAllReplicas in single endpoint mode so per-node counters no longer produce phantom failures (e.g. clickhouse.query.failed.count). ([#24266](https://github.com/DataDog/integrations-core/pull/24266))
* Fixes query completions payload always reporting a null service. ([#24632](https://github.com/DataDog/integrations-core/pull/24632))
* Standardize how the integration declares its Database Monitoring platform identifier, and bump the minimum ``datadog-checks-base`` version to 37.42.0. ([#24649](https://github.com/DataDog/integrations-core/pull/24649))

## 7.1.0 / 2026-07-08 / Agent 7.82.0

***Added***:

* Bump the minimum supported version of `datadog-checks-base` to 37.41.0. ([#24267](https://github.com/DataDog/integrations-core/pull/24267))

***Fixed***:

* Fix the `database_hostname` tag and metadata to always report the resolved database host instead of the `reported_hostname` override. ([#24247](https://github.com/DataDog/integrations-core/pull/24247))
* Remove duplicated `agent_hostname` logic now provided by the `DatabaseCheck` base class. ([#24268](https://github.com/DataDog/integrations-core/pull/24268))
* Remove duplicated tags logic now provided by the `DatabaseCheck` base class. ([#24272](https://github.com/DataDog/integrations-core/pull/24272))
* Remove duplicated `database_identifier` logic now provided by the `DatabaseCheck` base class. ([#24276](https://github.com/DataDog/integrations-core/pull/24276))

## 7.0.0 / 2026-06-09 / Agent 7.81.0

***Changed***:

* Update the list of supported ClickHouse versions and relevant metrics to the latest. ([#21294](https://github.com/DataDog/integrations-core/pull/21294))

***Added***:

* Add CPU time metrics (cpu_us, cpu_wait_us) to ClickHouse query metrics, query completions, and query errors. ([#23882](https://github.com/DataDog/integrations-core/pull/23882))
* Add ClickHouse schema collection: catalog payload (databases, tables, views, columns) under collect_schemas with include/exclude regex filters for databases and tables. ([#23899](https://github.com/DataDog/integrations-core/pull/23899))
* Add ClickHouse schema metrics: per-table size gauges and per-view refresh status gauges under schema_metrics. ([#23900](https://github.com/DataDog/integrations-core/pull/23900))

***Fixed***:

* Fix ClickHouse check to honor the reported_hostname config option and fall back to the agent hostname when connecting via localhost or 127.0.0.1. ([#23756](https://github.com/DataDog/integrations-core/pull/23756))
* Store advanced-queries metric definitions as JSON loaded on first check run. ([#23829](https://github.com/DataDog/integrations-core/pull/23829))
* Bump `datadog-checks-base` to `>=37.39.1`. ([#23950](https://github.com/DataDog/integrations-core/pull/23950))

## 6.7.0 / 2026-05-14 / Agent 7.80.0

***Added***:

* Add parts and merges monitoring (DBM): per-table gauges for parts, merges, mutations, and replication queue health, plus a per-cycle row-level event payload for the DBM Storage Health timeline view. ([#23361](https://github.com/DataDog/integrations-core/pull/23361))

***Fixed***:

* Fix SSL certificate verification being ignored when `verify: false` is set. The shared connection pool was created without TLS settings, causing `verify=False` to be silently ignored when clickhouse-connect skips its own TLS pool creation for a pre-supplied pool manager. ([#23450](https://github.com/DataDog/integrations-core/pull/23450))
* Skip emitting empty storage_health payloads when every parts-and-merges collection is empty. ([#23553](https://github.com/DataDog/integrations-core/pull/23553))

## 6.6.0 / 2026-04-15 / Agent 7.79.0

***Added***:

* Update dependencies ([#22996](https://github.com/DataDog/integrations-core/pull/22996))
* Add query error collection from system.query_log for DBM ([#23041](https://github.com/DataDog/integrations-core/pull/23041))
* Add support for ClickHouse explain plans. ([#23286](https://github.com/DataDog/integrations-core/pull/23286))

***Fixed***:

* Bump `datadog-checks-base` to `>=37.34.1`. Notable changes:
    - Reduce allocations in `StatementMetrics` by deferring dict construction and updating the previous-statements cache in place. ([#23075](https://github.com/DataDog/integrations-core/pull/23075)) ([#23282](https://github.com/DataDog/integrations-core/pull/23282))

## 6.5.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 6.4.1 / 2026-03-24

***Fixed***:

* Fix authentication regression where a missing `password` config option defaults to `None` instead of an empty string, causing ClickHouse to reject connections with error code 194. ([#23015](https://github.com/DataDog/integrations-core/pull/23015))

## 6.4.0 / 2026-03-18

***Added***:

* Add ClickHouse support for DBM with Query Metrics, Query Samples, and Query Completions ([#22341](https://github.com/DataDog/integrations-core/pull/22341))
* Update dependencies ([#22707](https://github.com/DataDog/integrations-core/pull/22707))

***Fixed***:

* Fix query_signature mismatch between DBM query metrics and query samples by using raw query text instead of ClickHouse's normalizeQuery() for obfuscation ([#22831](https://github.com/DataDog/integrations-core/pull/22831))
* Fix ClickHouse Cloud query undercounting by using per-node checkpoint tracking to prevent cross-node query_log flush races from skipping queries ([#22903](https://github.com/DataDog/integrations-core/pull/22903))

## 6.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 6.2.1 / 2025-12-22 / Agent 7.75.0

***Fixed***:

* Disable autogenerate session id ([#21886](https://github.com/DataDog/integrations-core/pull/21886))

## 6.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 6.1.0 / 2025-10-31 / Agent 7.73.0

***Added***:

* Added metric to fix typo (keerper to keeper). Old metric to be deprecated down the line. ([#21642](https://github.com/DataDog/integrations-core/pull/21642))

## 6.0.0 / 2025-10-02 / Agent 7.72.0

***Changed***:

* *BREAKING CHANGE* Modify Clickhouse integration to use the official HTTP connector ([#21310](https://github.com/DataDog/integrations-core/pull/21310))

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 5.3.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 5.3.0 / 2025-05-15 / Agent 7.67.0

***Added***:

* Update dependencies ([#20215](https://github.com/DataDog/integrations-core/pull/20215))

## 5.2.0 / 2025-02-20 / Agent 7.64.0

***Added***:

* Update dependencies ([#19576](https://github.com/DataDog/integrations-core/pull/19576))

## 5.1.0 / 2024-11-28 / Agent 7.61.0

***Added***:

* Add verify option when connecting to ClickHouse server. ([#19018](https://github.com/DataDog/integrations-core/pull/19018))

## 5.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))
* Add ability to pass a CA cert to Clickhouse ([#18677](https://github.com/DataDog/integrations-core/pull/18677))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 4.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 3.7.0 / 2024-09-05

***Added***:

* Update dependencies ([#18478](https://github.com/DataDog/integrations-core/pull/18478))

## 3.6.0 / 2024-07-05 / Agent 7.56.0

***Added***:

* Update dependencies ([#17817](https://github.com/DataDog/integrations-core/pull/17817))

## 3.5.0 / 2024-04-26 / Agent 7.54.0

***Added***:

* Add new ClickHouse metrics ([#17218](https://github.com/DataDog/integrations-core/pull/17218))

## 3.4.0 / 2024-03-22 / Agent 7.53.0

***Added***:

* Update custom_queries configuration to support optional collection_interval ([#16957](https://github.com/DataDog/integrations-core/pull/16957))
* Update dependencies ([#16963](https://github.com/DataDog/integrations-core/pull/16963))

***Fixed***:

* Document the `metric_prefix` option for custom queries ([#17061](https://github.com/DataDog/integrations-core/pull/17061))
* Update the configuration to include the `metric_prefix` option ([#17065](https://github.com/DataDog/integrations-core/pull/17065))

## 3.3.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update dependencies ([#16788](https://github.com/DataDog/integrations-core/pull/16788))

## 3.2.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 3.1.0 / 2023-09-29 / Agent 7.49.0

***Added***:

* Upgrade clickhouse-driver to 0.2.6 on Python 3 ([#15726](https://github.com/DataDog/integrations-core/pull/15726))
* Upgrade lz4 to 4.3.2 on Python 3 ([#15746](https://github.com/DataDog/integrations-core/pull/15746))

## 3.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 2.8.3 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 2.8.2 / 2023-01-20 / Agent 7.43.0

***Fixed***:

* Make service check tests unitary. Add metadata entrypoint ([#13753](https://github.com/DataDog/integrations-core/pull/13753))

## 2.8.1 / 2022-12-09 / Agent 7.42.0

***Fixed***:

* Update dependencies ([#13478](https://github.com/DataDog/integrations-core/pull/13478))

## 2.8.0 / 2022-08-05 / Agent 7.39.0

***Added***:

* Add active parts metric and support clickhouse 22 ([#12104](https://github.com/DataDog/integrations-core/pull/12104)) Thanks [spanneberg](https://github.com/spanneberg).

***Fixed***:

* Dependency updates ([#12653](https://github.com/DataDog/integrations-core/pull/12653))

## 2.7.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Upgrade dependencies ([#11726](https://github.com/DataDog/integrations-core/pull/11726))
* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

## 2.6.0 / 2022-02-19 / Agent 7.35.0

***Added***:

* Add `pyproject.toml` file ([#11327](https://github.com/DataDog/integrations-core/pull/11327))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))
* Remove unused `metric_prefix` in init_config ([#11464](https://github.com/DataDog/integrations-core/pull/11464))

## 2.5.1 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 2.5.0 / 2021-11-13 / Agent 7.33.0

***Added***:

* Update dependencies ([#10580](https://github.com/DataDog/integrations-core/pull/10580))
* Add runtime configuration validation ([#8895](https://github.com/DataDog/integrations-core/pull/8895))

## 2.4.1 / 2021-10-12 / Agent 7.32.0

***Fixed***:

* Bump base package requirements ([#10390](https://github.com/DataDog/integrations-core/pull/10390))

## 2.4.0 / 2021-10-04

***Added***:

* Sync configs with new option and bump base requirement ([#10315](https://github.com/DataDog/integrations-core/pull/10315))
* Update dependencies ([#10228](https://github.com/DataDog/integrations-core/pull/10228))

***Fixed***:

* Add server as generic tag ([#10100](https://github.com/DataDog/integrations-core/pull/10100))

## 2.3.0 / 2021-08-22 / Agent 7.31.0

***Added***:

* Add support for Clickhouse v21 ([#9235](https://github.com/DataDog/integrations-core/pull/9235))

## 2.2.1 / 2021-07-12 / Agent 7.30.0

***Fixed***:

* Bump base package dependency ([#9666](https://github.com/DataDog/integrations-core/pull/9666))

## 2.2.0 / 2021-05-28 / Agent 7.29.0

***Added***:

* Upgrade ClickHouse dependencies ([#9344](https://github.com/DataDog/integrations-core/pull/9344))

## 2.1.0 / 2021-04-19 / Agent 7.28.0

***Added***:

* Support Clickhouse metrics v20 ([#8779](https://github.com/DataDog/integrations-core/pull/8779))

## 2.0.2 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Rename config spec example consumer option `default` to `display_default` ([#8593](https://github.com/DataDog/integrations-core/pull/8593))
* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 2.0.1 / 2021-01-25 / Agent 7.26.0

***Fixed***:

* Remove `calculate_text_stack_trace` setting to allow the use of read-only accounts ([#6637](https://github.com/DataDog/integrations-core/pull/6637)) Thanks [TheMcGoose](https://github.com/TheMcGoose).

## 2.0.0 / 2020-10-31 / Agent 7.24.0

***Changed***:

* QueryManager - Prevent queries leaking between check instances ([#7750](https://github.com/DataDog/integrations-core/pull/7750))

***Added***:

* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

## 1.4.0 / 2020-09-21 / Agent 7.23.0

***Added***:

* Add config specs to clickhouse ([#7433](https://github.com/DataDog/integrations-core/pull/7433))

***Fixed***:

* Use database config template in existing specs ([#7548](https://github.com/DataDog/integrations-core/pull/7548))
* Fix style for the latest release of Black ([#7438](https://github.com/DataDog/integrations-core/pull/7438))

## 1.3.2 / 2020-07-09 / Agent 7.22.0

***Fixed***:

* Update `can_connect` service check status on each check run ([#7006](https://github.com/DataDog/integrations-core/pull/7006)) Thanks [isaachui](https://github.com/isaachui).

## 1.3.1 / 2020-06-19 / Agent 7.21.0

***Fixed***:

* Submit `can_connect` service check on each check run ([#6926](https://github.com/DataDog/integrations-core/pull/6926))

## 1.3.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.2.0 / 2020-04-04 / Agent 7.19.0

***Added***:

* Add `ddev test` option to verify support of new metrics ([#6141](https://github.com/DataDog/integrations-core/pull/6141))
* Add new metrics: `cache_dictionary.update_queue.batches`, `cache_dictionary.update_queue.keys`  ([#5976](https://github.com/DataDog/integrations-core/pull/5976))

***Fixed***:

* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))

## 1.1.0 / 2020-02-22 / Agent 7.18.0

***Added***:

* Add newly-documented metrics ([#5795](https://github.com/DataDog/integrations-core/pull/5795))
* Add new metric for tracking MySQL connections ([#5700](https://github.com/DataDog/integrations-core/pull/5700))

## 1.0.1 / 2020-01-24 / Agent 7.17.0

***Fixed***:

* Fix config ([#5551](https://github.com/DataDog/integrations-core/pull/5551))

## 1.0.0 / 2019-12-18

***Added***:

* Add ClickHouse integration ([#4957](https://github.com/DataDog/integrations-core/pull/4957))
