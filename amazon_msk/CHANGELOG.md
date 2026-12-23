# CHANGELOG - Amazon MSK

<!-- towncrier release notes start -->

## 8.0.1 / 2026-12-22

***Fixed***:

* Document the `target_info` option in the configuration example. ([#26208](https://github.com/DataDog/integrations-core/pull/26208))

## 8.0.0 / 2026-11-25

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Fixed***:

* Add the `collect_histograms_as_distributions` option to the configuration example and config models. ([#25590](https://github.com/DataDog/integrations-core/pull/25590))

## 7.12.0 / 2026-10-29 / Agent 7.86.0

***Added***:

* Update dependencies ([#25599](https://github.com/DataDog/integrations-core/pull/25599))

## 7.11.0 / 2026-10-27 / Agent 7.85.0

***Security***:

* Update boto3 to 1.43.119, which drops the Sectigo root that anchors the compromised eMudhra intermediates. ([#25797](https://github.com/DataDog/integrations-core/pull/25797))

## 7.10.0 / 2026-10-01

***Added***:

* Update dependencies ([#25284](https://github.com/DataDog/integrations-core/pull/25284))

## 7.9.0 / 2026-09-02 / Agent 7.84.0

***Added***:

* Update dependencies ([#24817](https://github.com/DataDog/integrations-core/pull/24817))

## 7.8.0 / 2026-08-05 / Agent 7.83.0

***Added***:

* Update dependencies ([#24321](https://github.com/DataDog/integrations-core/pull/24321))

## 7.7.0 / 2026-04-15 / Agent 7.79.0

***Added***:

* Update dependencies ([#22996](https://github.com/DataDog/integrations-core/pull/22996))

***Fixed***:

* Improve descriptions ([#23047](https://github.com/DataDog/integrations-core/pull/23047))

## 7.6.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 7.5.0 / 2026-03-18

***Added***:

* Update dependencies ([#22707](https://github.com/DataDog/integrations-core/pull/22707))

## 7.4.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 7.3.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 7.2.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))

## 7.2.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 7.1.0 / 2025-09-05 / Agent 7.71.0

***Added***:

* Update dependencies ([#21217](https://github.com/DataDog/integrations-core/pull/21217))

## 7.0.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 7.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

***Added***:

* Update dependencies ([#20561](https://github.com/DataDog/integrations-core/pull/20561))

## 6.7.0 / 2025-06-12 / Agent 7.68.0

***Added***:

* Update dependencies ([#20399](https://github.com/DataDog/integrations-core/pull/20399)), ([#20470](https://github.com/DataDog/integrations-core/pull/20470))

## 6.6.0 / 2025-05-15 / Agent 7.67.0

***Added***:

* Update dependencies ([#20215](https://github.com/DataDog/integrations-core/pull/20215))

## 6.5.0 / 2025-04-17 / Agent 7.66.0

***Added***:

* Update dependencies ([#19962](https://github.com/DataDog/integrations-core/pull/19962))

## 6.4.0 / 2025-03-19 / Agent 7.65.0

***Added***:

* Update dependencies ([#19687](https://github.com/DataDog/integrations-core/pull/19687))

## 6.3.0 / 2025-02-20 / Agent 7.64.0

***Added***:

* Allow for check to skip over nodes with empty `BrokerNodeInfo` fields ([#19552](https://github.com/DataDog/integrations-core/pull/19552))
* Update dependencies ([#19576](https://github.com/DataDog/integrations-core/pull/19576))

## 6.2.0 / 2025-01-25 / Agent 7.63.0

***Added***:

* Reduced the volume of logging from the `botocore` library ([#19376](https://github.com/DataDog/integrations-core/pull/19376))
* Update dependencies ([#19430](https://github.com/DataDog/integrations-core/pull/19430))

## 6.1.0 / 2025-01-16

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 6.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 5.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 4.11.0 / 2024-09-05

***Added***:

* Update dependencies ([#18478](https://github.com/DataDog/integrations-core/pull/18478))

## 4.10.0 / 2024-08-09 / Agent 7.57.0

***Added***:

* Update dependencies ([#18187](https://github.com/DataDog/integrations-core/pull/18187))

## 4.9.0 / 2024-07-05 / Agent 7.56.0

***Added***:

* Update dependencies ([#17817](https://github.com/DataDog/integrations-core/pull/17817)), ([#17953](https://github.com/DataDog/integrations-core/pull/17953))

***Fixed***:

* Update config model names ([#17802](https://github.com/DataDog/integrations-core/pull/17802))

## 4.8.0 / 2024-05-31

***Added***:

* Update dependencies ([#17424](https://github.com/DataDog/integrations-core/pull/17424)), ([#17519](https://github.com/DataDog/integrations-core/pull/17519))

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 4.7.0 / 2024-04-26 / Agent 7.54.0

***Added***:

* Update dependencies ([#17319](https://github.com/DataDog/integrations-core/pull/17319))
* Upgrade boto dependencies ([#17332](https://github.com/DataDog/integrations-core/pull/17332))

## 4.6.0 / 2024-03-22 / Agent 7.53.0

***Added***:

* Update dependencies ([#16899](https://github.com/DataDog/integrations-core/pull/16899)), ([#16963](https://github.com/DataDog/integrations-core/pull/16963))

## 4.5.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update dependencies ([#16788](https://github.com/DataDog/integrations-core/pull/16788))
* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))
* Bump dependencies ([#16858](https://github.com/DataDog/integrations-core/pull/16858))

## 4.4.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))
* Update dependencies ([#16394](https://github.com/DataDog/integrations-core/pull/16394)), ([#16448](https://github.com/DataDog/integrations-core/pull/16448)), ([#16502](https://github.com/DataDog/integrations-core/pull/16502))

***Fixed***:

* Fix TypeError when tags are undefined ([#16496](https://github.com/DataDog/integrations-core/pull/16496))

## 4.3.0 / 2023-11-10 / Agent 7.50.0

***Added***:

* Updated dependencies. ([#16154](https://github.com/DataDog/integrations-core/pull/16154))

## 4.2.0 / 2023-09-29 / Agent 7.49.0

***Added***:

* Update Boto3 dependency to 1.28.55 ([#15922](https://github.com/DataDog/integrations-core/pull/15922))

## 4.1.0 / 2023-08-18 / Agent 7.48.0

***Added***:

* Update dependencies for Agent 7.48 ([#15585](https://github.com/DataDog/integrations-core/pull/15585))

## 4.0.0 / 2023-08-10

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 3.5.0 / 2023-07-10 / Agent 7.47.0

***Added***:

* Bump dependencies for Agent 7.47 ([#15145](https://github.com/DataDog/integrations-core/pull/15145))

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 3.4.0 / 2023-05-26 / Agent 7.46.0

***Added***:

* Add an ignore_connection_errors option to the openmetrics check ([#14504](https://github.com/DataDog/integrations-core/pull/14504))

***Fixed***:

* Update dependencies ([#14594](https://github.com/DataDog/integrations-core/pull/14594))
* Update minimum datadog base package version ([#14463](https://github.com/DataDog/integrations-core/pull/14463))
* Deprecate `use_latest_spec` option ([#14446](https://github.com/DataDog/integrations-core/pull/14446))

## 3.3.0 / 2023-04-14 / Agent 7.45.0

***Added***:

* Update dependencies ([#14357](https://github.com/DataDog/integrations-core/pull/14357))

## 3.2.4 / 2023-03-03 / Agent 7.44.0

***Fixed***:

* Switch count method to monotonic count, that's correct for OM counts ([#13972](https://github.com/DataDog/integrations-core/pull/13972))
* Submit count versions of metrics that we mistakenly submit as gauges ([#13886](https://github.com/DataDog/integrations-core/pull/13886))

## 3.2.3 / 2023-01-20 / Agent 7.43.0

***Fixed***:

* Update dependencies ([#13726](https://github.com/DataDog/integrations-core/pull/13726))

## 3.2.2 / 2022-12-09 / Agent 7.42.0

***Fixed***:

* Update dependencies ([#13478](https://github.com/DataDog/integrations-core/pull/13478))

## 3.2.1 / 2022-10-28 / Agent 7.41.0

***Fixed***:

* Update dependencies ([#13205](https://github.com/DataDog/integrations-core/pull/13205))

## 3.2.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))

***Fixed***:

* Bump dependencies for 7.40 ([#12896](https://github.com/DataDog/integrations-core/pull/12896))

## 3.1.3 / 2022-08-05 / Agent 7.39.0

***Fixed***:

* Dependency updates ([#12653](https://github.com/DataDog/integrations-core/pull/12653))

## 3.1.2 / 2022-05-18 / Agent 7.37.0

***Fixed***:

* Fix extra metrics description example ([#12043](https://github.com/DataDog/integrations-core/pull/12043))

## 3.1.1 / 2022-05-15

***Fixed***:

* Upgrade dependencies ([#11958](https://github.com/DataDog/integrations-core/pull/11958))

## 3.1.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Upgrade dependencies ([#11726](https://github.com/DataDog/integrations-core/pull/11726))
* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 3.0.0 / 2022-02-19 / Agent 7.35.0

***Changed***:

* Add tls_protocols_allowed option documentation ([#11251](https://github.com/DataDog/integrations-core/pull/11251))

***Added***:

* Allow disabling querying an exporter ([#11306](https://github.com/DataDog/integrations-core/pull/11306))
* Add `pyproject.toml` file ([#11313](https://github.com/DataDog/integrations-core/pull/11313))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 2.1.1 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 2.1.0 / 2021-11-13 / Agent 7.33.0

***Added***:

* Document new include_labels option ([#10617](https://github.com/DataDog/integrations-core/pull/10617))
* Document new use_process_start_time option ([#10601](https://github.com/DataDog/integrations-core/pull/10601))
* Update dependencies ([#10580](https://github.com/DataDog/integrations-core/pull/10580))

## 2.0.2 / 2021-10-15 / Agent 7.32.0

***Fixed***:

* [OpenMetricsV2] Allow empty namespaces ([#10420](https://github.com/DataDog/integrations-core/pull/10420))

## 2.0.1 / 2021-10-12

***Fixed***:

* Account for errors in boto client creation ([#10386](https://github.com/DataDog/integrations-core/pull/10386))

## 2.0.0 / 2021-10-04

***Changed***:

* Update Amazon MSK documentation to the new implementation ([#9993](https://github.com/DataDog/integrations-core/pull/9993))

***Added***:

* Update dependencies ([#10228](https://github.com/DataDog/integrations-core/pull/10228))
* Add proxy support in client initialization ([#10188](https://github.com/DataDog/integrations-core/pull/10188))
* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))
* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

***Fixed***:

* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 1.8.1 / 2021-07-16 / Agent 7.30.0

***Fixed***:

* Describe py3 requirement of use_openmetrics option ([#9714](https://github.com/DataDog/integrations-core/pull/9714))

## 1.8.0 / 2021-07-12

***Added***:

* Add metrics from label IDs ([#9643](https://github.com/DataDog/integrations-core/pull/9643))
* Upgrade some core dependencies ([#9499](https://github.com/DataDog/integrations-core/pull/9499))

***Fixed***:

* Raise exception if attempting to use new style openmetrics with py2 ([#9613](https://github.com/DataDog/integrations-core/pull/9613))

## 1.7.0 / 2021-05-28 / Agent 7.29.0

***Added***:

* Support "ignore_tags" configuration ([#9392](https://github.com/DataDog/integrations-core/pull/9392))

***Fixed***:

* Fix `metrics` option type for legacy OpenMetrics config spec ([#9318](https://github.com/DataDog/integrations-core/pull/9318)) Thanks [jejikenwogu](https://github.com/jejikenwogu).

## 1.6.0 / 2021-04-19 / Agent 7.28.0

***Added***:

* Allow the use of the new OpenMetrics implementation ([#9082](https://github.com/DataDog/integrations-core/pull/9082))
* Add runtime configuration validation ([#8883](https://github.com/DataDog/integrations-core/pull/8883))

***Fixed***:

* Bump minimum base package ([#9107](https://github.com/DataDog/integrations-core/pull/9107))

## 1.5.0 / 2021-03-24

***Added***:

* Add `kafka_consumer_group_ConsumerLagMetrics_Value` metric ([#9027](https://github.com/DataDog/integrations-core/pull/9027)) Thanks [idarlington](https://github.com/idarlington).
* Allow prometheus metrics path to be configurable ([#9028](https://github.com/DataDog/integrations-core/pull/9028))

## 1.4.1 / 2021-01-25 / Agent 7.26.0

***Fixed***:

* Hide auto-populated prometheus_url from config spec ([#8330](https://github.com/DataDog/integrations-core/pull/8330))
* Update prometheus_metrics_prefix documentation ([#8236](https://github.com/DataDog/integrations-core/pull/8236))

## 1.4.0 / 2020-12-11 / Agent 7.25.0

***Added***:

* Add ability to assume a specified role when retrieving MSK metadata ([#8118](https://github.com/DataDog/integrations-core/pull/8118)) Thanks [garrett528](https://github.com/garrett528).

## 1.3.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Sync openmetrics config specs with new option ignore_metrics_by_labels ([#7823](https://github.com/DataDog/integrations-core/pull/7823))
* Add ability to dynamically get authentication information ([#7660](https://github.com/DataDog/integrations-core/pull/7660))

## 1.2.0 / 2020-09-21 / Agent 7.23.0

***Added***:

* Add RequestsWrapper option to support UTF-8 for basic auth ([#7441](https://github.com/DataDog/integrations-core/pull/7441))
* Add config specs ([#7291](https://github.com/DataDog/integrations-core/pull/7291))

## 1.1.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.0.0 / 2019-12-03 / Agent 7.16.1

***Added***:

* Add Amazon MSK integration ([#5127](https://github.com/DataDog/integrations-core/pull/5127))
