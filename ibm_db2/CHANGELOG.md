# CHANGELOG - IBM Db2

<!-- towncrier release notes start -->

## 4.7.0 / 2026-12-22

***Added***:

* Add schema collection support for IBM Db2 Database Monitoring. ([#25330](https://github.com/DataDog/integrations-core/pull/25330))
* Collect Db2 wait events and blockers with query activity. ([#26391](https://github.com/DataDog/integrations-core/pull/26391))
* Collect obfuscated execution plans from cached Db2 sections when explicitly enabled. ([#26392](https://github.com/DataDog/integrations-core/pull/26392))
* Add Db2 database resource counters and per-index and per-table activity metrics. ([#26468](https://github.com/DataDog/integrations-core/pull/26468))
* Add estimated Db2 index size, table size, and table row count metrics. ([#26469](https://github.com/DataDog/integrations-core/pull/26469))

***Fixed***:

* Clarify Db2 schema collection settings and refresh the CLI package documentation link. ([#26355](https://github.com/DataDog/integrations-core/pull/26355))

## 4.6.0 / 2026-11-25

***Added***:

* Add opt-in Query Activity collection for IBM Db2 Database Monitoring, with obfuscated running-query snapshots, execution identifiers, elapsed time, session context, SQL comments, and truncation indicators. ([#26078](https://github.com/DataDog/integrations-core/pull/26078))

## 4.5.0 / 2026-10-29 / Agent 7.86.0

***Added***:

* Add Database Monitoring for IBM Db2 with query metrics and obfuscated full query text. Custom queries now run asynchronously on dedicated connections and submit metrics in the background, even when Database Monitoring is disabled. ([#25329](https://github.com/DataDog/integrations-core/pull/25329))

## 4.4.0 / 2026-08-05 / Agent 7.83.0

***Security***:

* Expand the set of configuration fields protected behind integration security settings. ([#24646](https://github.com/DataDog/integrations-core/pull/24646))

## 4.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 4.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 4.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 4.0.1 / 2024-11-28 / Agent 7.61.0

***Fixed***:

* Fixes 'unable to import module' on Windows ([#18908](https://github.com/DataDog/integrations-core/pull/18908))

## 4.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 3.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 2.2.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 2.1.0 / 2023-10-26 / Agent 7.50.0

***Added***:

* Add option to control the connection timeout ([#14110](https://github.com/DataDog/integrations-core/pull/14110))

## 2.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 1.11.3 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 1.11.2 / 2022-09-22 / Agent 7.40.0

***Fixed***:

* Emit critical service check when connection is lost ([#12995](https://github.com/DataDog/integrations-core/pull/12995))

## 1.11.1 / 2022-08-26

***Fixed***:

* Get a connection every check run ([#12736](https://github.com/DataDog/integrations-core/pull/12736))

## 1.11.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

## 1.10.1 / 2022-03-01 / Agent 7.35.0

***Fixed***:

* Set enum of security option ([#11584](https://github.com/DataDog/integrations-core/pull/11584))

## 1.10.0 / 2022-02-19

***Added***:

* Add Security parameter ([#11236](https://github.com/DataDog/integrations-core/pull/11236)) Thanks [martintietz](https://github.com/martintietz).
* Add `pyproject.toml` file ([#11368](https://github.com/DataDog/integrations-core/pull/11368))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 1.9.1 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 1.9.0 / 2021-11-13 / Agent 7.33.0

***Added***:

* Add runtime configuration validation ([#8934](https://github.com/DataDog/integrations-core/pull/8934))

## 1.8.1 / 2021-10-21

***Fixed***:

* Modify can_connect to emit every run ([#10455](https://github.com/DataDog/integrations-core/pull/10455))

## 1.8.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Sync configs with new option and bump base requirement ([#10315](https://github.com/DataDog/integrations-core/pull/10315))

## 1.7.0 / 2021-08-22 / Agent 7.31.0

***Added***:

* Log message for invalid queries ([#9797](https://github.com/DataDog/integrations-core/pull/9797))

## 1.6.1 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 1.6.0 / 2020-12-11 / Agent 7.25.0

***Added***:

* Add config specs ([#8007](https://github.com/DataDog/integrations-core/pull/8007))

## 1.5.1 / 2020-10-31 / Agent 7.24.0

***Fixed***:

* Fix default port value ([#7658](https://github.com/DataDog/integrations-core/pull/7658))

## 1.5.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.4.1 / 2020-04-04 / Agent 7.19.0

***Fixed***:

* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))

## 1.4.0 / 2020-01-30 / Agent 7.18.0

***Added***:

* Add parameters for SSL configuration ([#5587](https://github.com/DataDog/integrations-core/pull/5587))

## 1.3.0 / 2020-01-13 / Agent 7.17.0

***Added***:

* Use lazy logging format ([#5398](https://github.com/DataDog/integrations-core/pull/5398))
* Use lazy logging format ([#5377](https://github.com/DataDog/integrations-core/pull/5377))
* Add version metadata ([#5262](https://github.com/DataDog/integrations-core/pull/5262))

## 1.2.0 / 2019-12-16

***Added***:

* Retry connection after closed connection ([#5194](https://github.com/DataDog/integrations-core/pull/5194))

## 1.1.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Adhere to code style ([#3518](https://github.com/DataDog/integrations-core/pull/3518))

## 1.0.1 / 2019-04-10 / Agent 6.11.0

***Fixed***:

* Change `ibm_db2.connection.max` to gauge ([#3602](https://github.com/DataDog/integrations-core/pull/3602))

## 1.0.0 / 2019-03-29

***Added***:

* Add IBM Db2 ([#3095](https://github.com/DataDog/integrations-core/pull/3095))
