# CHANGELOG - couchbase

<!-- towncrier release notes start -->

## 7.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

## 6.5.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 6.4.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 6.3.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 6.2.0 / 2025-10-31 / Agent 7.73.0

***Added***:

* Changed Server and Sync Gateway versions to reflect current EOL status. This adds 45 new Sync Gateway metrics covering cache usage, replication errors/throttling, compaction and resync activity, REST API traffic, replication bandwidth, resource utilization, and fatal error signals — giving operators clearer visibility into performance, reliability, and system health. ([#21284](https://github.com/DataDog/integrations-core/pull/21284))

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))

## 6.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 6.0.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 6.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

## 5.1.0 / 2025-01-16 / Agent 7.63.0

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 5.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 4.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 3.2.1 / 2024-05-31 / Agent 7.55.0

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 3.2.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 3.1.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 3.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))
* [Couchbase] Adds cmd_lookup per bucket and cleans metadata ([#15299](https://github.com/DataDog/integrations-core/pull/15299))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 2.2.1 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 2.2.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))

## 2.1.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 2.0.0 / 2022-02-19 / Agent 7.35.0

***Changed***:

* Add tls_protocols_allowed option documentation ([#11251](https://github.com/DataDog/integrations-core/pull/11251))

***Added***:

* Add `pyproject.toml` file ([#11334](https://github.com/DataDog/integrations-core/pull/11334))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 1.19.0 / 2022-01-08 / Agent 7.34.0

***Added***:

* Add support for Index Statistics metrics ([#10784](https://github.com/DataDog/integrations-core/pull/10784))

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 1.18.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Add runtime configuration validation ([#8902](https://github.com/DataDog/integrations-core/pull/8902))
* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))

***Fixed***:

* Bump base package dependency ([#10218](https://github.com/DataDog/integrations-core/pull/10218))
* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 1.17.0 / 2021-03-01 / Agent 7.27.0

***Added***:

* Add support for Sync Gateway metrics ([#8691](https://github.com/DataDog/integrations-core/pull/8691))
* Refactor and use new Agent signature ([#8712](https://github.com/DataDog/integrations-core/pull/8712))

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 1.16.1 / 2021-01-25 / Agent 7.26.0

***Fixed***:

* Fix error log message ([#8271](https://github.com/DataDog/integrations-core/pull/8271))

## 1.16.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Add ability to dynamically get authentication information ([#7660](https://github.com/DataDog/integrations-core/pull/7660))
* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

## 1.15.0 / 2020-09-21 / Agent 7.23.0

***Added***:

* Add config specs ([#7466](https://github.com/DataDog/integrations-core/pull/7466))

## 1.14.1 / 2020-08-10 / Agent 7.22.0

***Fixed***:

* Update ntlm_domain example ([#7118](https://github.com/DataDog/integrations-core/pull/7118))

## 1.14.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Add note about warning concurrency ([#6967](https://github.com/DataDog/integrations-core/pull/6967))

## 1.13.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.12.2 / 2020-04-04 / Agent 7.19.0

***Fixed***:

* Update deprecated imports ([#6088](https://github.com/DataDog/integrations-core/pull/6088))
* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))
* Update `conf.yaml.example` log collection section ([#5977](https://github.com/DataDog/integrations-core/pull/5977))

## 1.12.1 / 2019-12-06 / Agent 7.16.0

***Fixed***:

* Fix version metadata parsing ([#5148](https://github.com/DataDog/integrations-core/pull/5148))

## 1.12.0 / 2019-12-02

***Added***:

* add version metadata ([#4985](https://github.com/DataDog/integrations-core/pull/4985))
* Standardize logging format ([#4905](https://github.com/DataDog/integrations-core/pull/4905))
* Add auth type to RequestsWrapper ([#4708](https://github.com/DataDog/integrations-core/pull/4708))

## 1.11.0 / 2019-09-23 / Agent 6.15.0

***Added***:

* Add option to override KRB5CCNAME env var ([#4578](https://github.com/DataDog/integrations-core/pull/4578))

***Fixed***:

* Fix typo for couchbase.by_node.cluster_membership service check ([#4565](https://github.com/DataDog/integrations-core/pull/4565))

## 1.10.0 / 2019-09-16

***Added***:

* Add log documentation in the example configuration file ([#4537](https://github.com/DataDog/integrations-core/pull/4537))

## 1.9.1 / 2019-08-30 / Agent 6.14.0

***Fixed***:

* Update class signature to support the RequestsWrapper ([#4469](https://github.com/DataDog/integrations-core/pull/4469))

## 1.9.0 / 2019-08-24

***Added***:

* Add RequestsWrapper to couchbase ([#4119](https://github.com/DataDog/integrations-core/pull/4119))

## 1.8.1 / 2019-07-12 / Agent 6.13.0

***Fixed***:

* Change `couchbase.by_bucket.avg_bg_wait_time` metric unit from second to microsecond ([#4078](https://github.com/DataDog/integrations-core/pull/4078))

## 1.8.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Adhere to code style ([#3494](https://github.com/DataDog/integrations-core/pull/3494))

## 1.7.1 / 2019-03-29 / Agent 6.11.0

***Fixed***:

* Fixed a typo in the example config file ([#3173](https://github.com/DataDog/integrations-core/pull/3173))

## 1.7.0 / 2019-01-04 / Agent 6.9.0

***Added***:

* Support Python 3 ([#2851](https://github.com/DataDog/integrations-core/pull/2851))

***Fixed***:

* Stop using deprecated 'device_name' parameter. ([#2847](https://github.com/DataDog/integrations-core/pull/2847))

## 1.6.1 / 2018-11-23 / Agent 6.8.0

***Fixed***:

* Keep running the check when one endpoint fails ([#2638](https://github.com/DataDog/integrations-core/pull/2638))

## 1.6.0 / 2018-11-14

***Added***:

* Add ssl_verify option ([#2584](https://github.com/DataDog/integrations-core/pull/2584))

***Fixed***:

* Use raw string literals when \ is present ([#2465](https://github.com/DataDog/integrations-core/pull/2465))

## 1.5.1 / 2018-09-04 / Agent 6.5.0

***Fixed***:

* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 1.5.0 / 2018-06-20 / Agent 6.4.0

***Added***:

* Add Couchbase health and cluster membership service checks and alerts ([#1593](https://github.com/DataDog/integrations-core/pull/1593))

## 1.4.0 / 2018-06-07

***Added***:

* Package `auto_conf.yaml` for appropriate integrations ([#1664](https://github.com/DataDog/integrations-core/pull/1664))

***Fixed***:

* Couchbase integration was not working during server set up ([#1571](https://github.com/DataDog/integrations-core/pull/1571))

## 1.3.0 / 2018-05-11

***Added***:

* Hardcode the 8091 port in the Autodiscovery template ([#1444](https://github.com/DataDog/integrations-core/pull/1444) for more information)

## 1.2.0 / 2017-11-21

***Added***:

* Update auto_conf template to support agent 6 and 5.20+ ([#860](https://github)com/DataDog/integrations-core/issues/860)

## 1.1.1 / 2017-09-12

***Fixed***:

* Fix the conversion of request_time* metrics ([#705](https://github)com/DataDog/integrations-core/issues/705)

## 1.1.0 / 2017-07-18

***Added***:

* Add new metrics for query monitoring ([#405](https://github.com/DataDog/integrations-core/issues/405))

## 1.0.0 / 2017-03-22

***Added***:

* adds couchbase integration.
