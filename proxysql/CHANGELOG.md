# CHANGELOG - ProxySQL

<!-- towncrier release notes start -->

## 8.1.0 / 2026-12-22

***Added***:

* Add support for ProxySQL 3.x. When ProxySQL serves PostgreSQL, the check collects its statistics as `proxysql.pgsql.*` metrics. `connection_pool_metrics` also reports each backend's status as `proxysql.backend.status.<status>` and `proxysql.pgsql.backend.status.<status>` metrics. ([#26404](https://github.com/DataDog/integrations-core/pull/26404))

***Fixed***:

* Fix `all_backends_metrics` for a stats-only user and `proxysql.memory.query_digest_memory` on ProxySQL 3.x. ([#26404](https://github.com/DataDog/integrations-core/pull/26404))
* Count backends in the `SHUNNED_REPLICATION_LAG` and `SHUNNED_AWS_BGD` statuses in the `all_backends_metrics` group. ([#26516](https://github.com/DataDog/integrations-core/pull/26516))

## 8.0.0 / 2026-12-22

***Changed***:

* Upgrade `pymysql` to 1.2.4. Connections with `tls_verify: true` now fail if the server does not support TLS instead of falling back to plaintext. ([#26335](https://github.com/DataDog/integrations-core/pull/26335))

## 7.7.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 7.6.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 7.5.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 7.4.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 7.3.0 / 2025-09-05 / Agent 7.71.0

***Added***:

* Update dependencies ([#21217](https://github.com/DataDog/integrations-core/pull/21217))

## 7.2.0 / 2025-07-10 / Agent 7.69.0

***Added***:

* Add new `proxysql.all_backends.count` metric. ([#20582](https://github.com/DataDog/integrations-core/pull/20582))

## 7.1.0 / 2025-01-16 / Agent 7.63.0

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 7.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 6.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 5.1.1 / 2024-06-11 / Agent 7.54.1

***Fixed***:

* Bump the `pymysql` version to 1.1.1 on Python 3 ([#17696](https://github.com/DataDog/integrations-core/pull/17696))

## 5.1.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 5.0.1 / 2023-10-26 / Agent 7.50.0

***Fixed***:

* Bump the `pymysql` version to 1.1.0 on Python 3 ([#16042](https://github.com/DataDog/integrations-core/pull/16042))

## 5.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 4.0.1 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 4.0.0 / 2022-08-05 / Agent 7.39.0

***Changed***:

* Use stats database for proxysql backends count ([#12555](https://github.com/DataDog/integrations-core/pull/12555)) Thanks [aymeric-ledizes](https://github.com/aymeric-ledizes).

***Fixed***:

* Pin `pymysql` to `0.10.1` ([#12612](https://github.com/DataDog/integrations-core/pull/12612))

## 3.6.0 / 2022-04-27 / Agent 7.37.0

***Added***:

* Add `backends.count` metric ([#11812](https://github.com/DataDog/integrations-core/pull/11812)) Thanks [aymeric-ledizes](https://github.com/aymeric-ledizes).

## 3.5.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Upgrade dependencies ([#11726](https://github.com/DataDog/integrations-core/pull/11726))
* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

## 3.4.0 / 2022-02-19 / Agent 7.35.0

***Added***:

* Add `pyproject.toml` file ([#11422](https://github.com/DataDog/integrations-core/pull/11422))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 3.3.1 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 3.3.0 / 2021-11-02 / Agent 7.33.0

***Added***:

* Add pool.latency_us and correct unit for pool.latency_ms ([#10335](https://github.com/DataDog/integrations-core/pull/10335))

## 3.2.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

## 3.1.0 / 2021-08-22 / Agent 7.31.0

***Added***:

* Add runtime configuration validation ([#8975](https://github.com/DataDog/integrations-core/pull/8975))
* Support `SHUNNED_REPLICATION_LAG` status for `proxysql.backend.status` service check ([#9738](https://github.com/DataDog/integrations-core/pull/9738))

## 3.0.1 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 3.0.0 / 2021-01-25 / Agent 7.26.0

***Changed***:

* Update ProxySQL check to use TLS context wrapper ([#8243](https://github.com/DataDog/integrations-core/pull/8243))

***Added***:

* Add version verification for datadog-checks-base ([#8255](https://github.com/DataDog/integrations-core/pull/8255))

## 2.0.0 / 2020-10-31 / Agent 7.24.0

***Changed***:

* QueryManager - Prevent queries leaking between check instances ([#7750](https://github.com/DataDog/integrations-core/pull/7750))

***Fixed***:

* Fix config typo ([#7843](https://github.com/DataDog/integrations-core/pull/7843))

## 1.2.2 / 2020-09-21 / Agent 7.23.0

***Fixed***:

* Fix style for the latest release of Black ([#7438](https://github.com/DataDog/integrations-core/pull/7438))

## 1.2.1 / 2020-07-03 / Agent 7.21.0

***Fixed***:

* Revert/Remove unnecessary `database_name` config ([#7049](https://github.com/DataDog/integrations-core/pull/7049))

## 1.2.0 / 2020-06-29

***Added***:

* Allow proxysql checks to specify stats database name ([#6835](https://github.com/DataDog/integrations-core/pull/6835)) Thanks [tabacco](https://github.com/tabacco).

## 1.1.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.0.0 / 2020-04-03 / Agent 7.19.0

***Added***:

* New Integration ProxySQL ([#6144](https://github.com/DataDog/integrations-core/pull/6144))
