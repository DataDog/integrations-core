# CHANGELOG - haproxy

<!-- towncrier release notes start -->

## 9.0.1 / 2026-12-22

***Fixed***:

* Document the `target_info` option in the configuration example. ([#26208](https://github.com/DataDog/integrations-core/pull/26208))

## 9.0.0 / 2026-11-25

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Fixed***:

* Add the `collect_histograms_as_distributions` option to the configuration example and config models. ([#25590](https://github.com/DataDog/integrations-core/pull/25590))

## 8.5.0 / 2026-08-05 / Agent 7.83.0

***Added***:

* Add container-based config discovery support. ([#24572](https://github.com/DataDog/integrations-core/pull/24572))

## 8.4.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Improve descriptions ([#23047](https://github.com/DataDog/integrations-core/pull/23047))

## 8.4.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 8.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 8.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 8.1.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))
* Fix schema issue on `ignore_metrics_by_labels` field ([#21583](https://github.com/DataDog/integrations-core/pull/21583))

## 8.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 8.0.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 8.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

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

## 5.2.2 / 2024-07-05 / Agent 7.55.0

***Fixed***:

* Update config model names ([#17802](https://github.com/DataDog/integrations-core/pull/17802))

## 5.2.1 / 2024-05-31

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 5.2.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 5.1.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 5.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 4.6.1 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 4.6.0 / 2023-05-26 / Agent 7.46.0

***Added***:

* Add an ignore_connection_errors option to the openmetrics check ([#14504](https://github.com/DataDog/integrations-core/pull/14504))

***Fixed***:

* Update minimum datadog base package version ([#14463](https://github.com/DataDog/integrations-core/pull/14463))
* Deprecate `use_latest_spec` option ([#14446](https://github.com/DataDog/integrations-core/pull/14446))

## 4.5.0 / 2023-03-03 / Agent 7.44.0

***Added***:

* Bump versions and update metrics ([#13925](https://github.com/DataDog/integrations-core/pull/13925)) Thanks [wdauchy](https://github.com/wdauchy).

## 4.4.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))

## 4.3.1 / 2022-05-18 / Agent 7.37.0

***Fixed***:

* Fix extra metrics description example ([#12043](https://github.com/DataDog/integrations-core/pull/12043))

## 4.3.0 / 2022-05-15

***Added***:

* Support dynamic bearer tokens (Bound Service Account Token Volume) ([#11915](https://github.com/DataDog/integrations-core/pull/11915))

## 4.2.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 4.1.0 / 2022-02-19 / Agent 7.35.0

***Added***:

* Add `pyproject.toml` file ([#11358](https://github.com/DataDog/integrations-core/pull/11358))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 4.0.0 / 2022-02-16

***Changed***:

* Add tls_protocols_allowed option documentation ([#11251](https://github.com/DataDog/integrations-core/pull/11251))

***Added***:

* Support the new OpenMetrics V2 implementation ([#11485](https://github.com/DataDog/integrations-core/pull/11485))

## 3.3.2 / 2022-01-21 / Agent 7.34.0

***Fixed***:

* Fix license header dates in autogenerated files ([#11187](https://github.com/DataDog/integrations-core/pull/11187))

## 3.3.1 / 2022-01-18

***Fixed***:

* Fix the type of `bearer_token_auth` ([#11144](https://github.com/DataDog/integrations-core/pull/11144))

## 3.3.0 / 2022-01-08

***Added***:

* Add support for Haproxy v2.5 ([#10651](https://github.com/DataDog/integrations-core/pull/10651)) Thanks [wdauchy](https://github.com/wdauchy).

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))
* Fix server agg check status in 2.4 ([#10796](https://github.com/DataDog/integrations-core/pull/10796)) Thanks [wdauchy](https://github.com/wdauchy).

## 3.2.0 / 2021-11-13 / Agent 7.33.0

***Added***:

* Document new include_labels option ([#10617](https://github.com/DataDog/integrations-core/pull/10617))
* Document new use_process_start_time option ([#10601](https://github.com/DataDog/integrations-core/pull/10601))

## 3.1.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))
* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

***Fixed***:

* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 3.0.0 / 2021-08-22 / Agent 7.31.0

***Changed***:

* Remove messages for integrations for OK service checks ([#9888](https://github.com/DataDog/integrations-core/pull/9888))

***Added***:

* Use `display_default` as a fallback for `default` when validating config models ([#9739](https://github.com/DataDog/integrations-core/pull/9739))

## 2.18.1 / 2021-06-07 / Agent 7.29.0

***Fixed***:

* Fix `collect_aggregates_only` option type in example config ([#9473](https://github.com/DataDog/integrations-core/pull/9473))

## 2.18.0 / 2021-05-28

***Added***:

* Support "ignore_tags" configuration ([#9392](https://github.com/DataDog/integrations-core/pull/9392))
* Add runtime configuration validation ([#8924](https://github.com/DataDog/integrations-core/pull/8924))

## 2.17.0 / 2021-03-07 / Agent 7.27.0

***Added***:

* Add listener stats ([#8723](https://github.com/DataDog/integrations-core/pull/8723)) Thanks [wdauchy](https://github.com/wdauchy).
* Add metrics for sticktable ([#8642](https://github.com/DataDog/integrations-core/pull/8642)) Thanks [wdauchy](https://github.com/wdauchy).
* haproxy: prepare v2.4 release ([#8623](https://github.com/DataDog/integrations-core/pull/8623)) Thanks [wdauchy](https://github.com/wdauchy).
* Add build_info metric ([#8554](https://github.com/DataDog/integrations-core/pull/8554)) Thanks [wdauchy](https://github.com/wdauchy).

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 2.16.0 / 2021-01-24 / Agent 7.26.0

***Added***:

* Revert "Update base package pin (#8426)" ([#8436](https://github.com/DataDog/integrations-core/pull/8436))

***Fixed***:

* Remove class substitution logic for new OpenMetrics base class ([#8435](https://github.com/DataDog/integrations-core/pull/8435))

## 2.15.0 / 2021-01-22

***Added***:

* Update base package pin ([#8426](https://github.com/DataDog/integrations-core/pull/8426))

***Fixed***:

* Adding support for v2.3 ([#8325](https://github.com/DataDog/integrations-core/pull/8325)) Thanks [wdauchy](https://github.com/wdauchy).

## 2.14.2 / 2021-01-11

***Fixed***:

* Fix typo for ssl reuse metric ([#8203](https://github.com/DataDog/integrations-core/pull/8203)) Thanks [wdauchy](https://github.com/wdauchy).
* Update prometheus_metrics_prefix documentation ([#8236](https://github.com/DataDog/integrations-core/pull/8236))

## 2.14.1 / 2020-11-24 / Agent 7.25.0

***Fixed***:

* Increase robustness of parsing of Unix socket responses in legacy implementation ([#8080](https://github.com/DataDog/integrations-core/pull/8080))

## 2.14.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Sync openmetrics config specs with new option ignore_metrics_by_labels ([#7823](https://github.com/DataDog/integrations-core/pull/7823))
* Add ability to dynamically get authentication information ([#7660](https://github.com/DataDog/integrations-core/pull/7660))

## 2.13.0 / 2020-10-06

***Added***:

* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))
* Send bytes.in/out.total metrics to legacy implementation ([#7722](https://github.com/DataDog/integrations-core/pull/7722))

## 2.12.0 / 2020-09-30

***Added***:

* Add new implementation to support Prometheus endpoint ([#7620](https://github.com/DataDog/integrations-core/pull/7620))

## 2.11.0 / 2020-09-21 / Agent 7.23.0

***Added***:

* Add config spec ([#7625](https://github.com/DataDog/integrations-core/pull/7625))
* Refactor check to support new implementation ([#7587](https://github.com/DataDog/integrations-core/pull/7587))
* Do not use instance in check method ([#7534](https://github.com/DataDog/integrations-core/pull/7534))

***Fixed***:

* Extract version utils ([#7533](https://github.com/DataDog/integrations-core/pull/7533))

## 2.10.2 / 2020-09-09

***Fixed***:

* Add regex tags in status metrics ([#7524](https://github.com/DataDog/integrations-core/pull/7524))
* Fix style for the latest release of Black ([#7438](https://github.com/DataDog/integrations-core/pull/7438))

## 2.10.1 / 2020-08-10 / Agent 7.22.0

***Fixed***:

* Update ntlm_domain example ([#7118](https://github.com/DataDog/integrations-core/pull/7118))

## 2.10.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Add note about warning concurrency ([#6967](https://github.com/DataDog/integrations-core/pull/6967))

***Fixed***:

* Fix version parsing with haproxy enterprise version ([#6774](https://github.com/DataDog/integrations-core/pull/6774))

## 2.9.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 2.8.1 / 2020-05-05 / Agent 7.19.2

***Fixed***:

* Handle empty response from show table ([#6579](https://github.com/DataDog/integrations-core/pull/6579))

## 2.8.0 / 2020-04-04 / Agent 7.19.0

***Added***:

* Gather stick-table metrics ([#6158](https://github.com/DataDog/integrations-core/pull/6158))

***Fixed***:

* Revert `to_native_string` to `to_string` for integrations ([#6238](https://github.com/DataDog/integrations-core/pull/6238))

## 2.7.2 / 2020-03-24

***Fixed***:

* Fix event submission on Python 3 ([#6138](https://github.com/DataDog/integrations-core/pull/6138))
* Update deprecated imports ([#6088](https://github.com/DataDog/integrations-core/pull/6088))
* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))
* Rename `to_string()` utility to `to_native_string()` ([#5996](https://github.com/DataDog/integrations-core/pull/5996))

## 2.7.1 / 2020-02-25 / Agent 7.18.0

***Fixed***:

* Document disable_legacy_service_tag and bump checks_base requirement ([#5835](https://github.com/DataDog/integrations-core/pull/5835))

## 2.7.0 / 2020-02-22

***Deprecated***:

* Deprecate `service` tag ([#5550](https://github.com/DataDog/integrations-core/pull/5550))

***Added***:

* Add an option to skip reporting during restarts ([#5571](https://github.com/DataDog/integrations-core/pull/5571)) Thanks [dd-adn](https://github.com/dd-adn).

## 2.6.0 / 2020-01-13 / Agent 7.17.0

***Added***:

* Use lazy logging format ([#5398](https://github.com/DataDog/integrations-core/pull/5398))
* Use lazy logging format ([#5377](https://github.com/DataDog/integrations-core/pull/5377))

## 2.5.1 / 2019-12-13 / Agent 7.16.0

***Fixed***:

* Handle failure on version endpoint ([#5208](https://github.com/DataDog/integrations-core/pull/5208))

## 2.5.0 / 2019-12-02

***Added***:

* Submit version metadata ([#4851](https://github.com/DataDog/integrations-core/pull/4851))
* Add auth type to RequestsWrapper ([#4708](https://github.com/DataDog/integrations-core/pull/4708))

## 2.4.0 / 2019-10-11 / Agent 6.15.0

***Added***:

* Add option to override KRB5CCNAME env var ([#4578](https://github.com/DataDog/integrations-core/pull/4578))

## 2.3.0 / 2019-08-24 / Agent 6.14.0

***Added***:

* Add requests wrapper to haproxy ([#4219](https://github.com/DataDog/integrations-core/pull/4219))

## 2.2.0 / 2019-06-01 / Agent 6.12.0

***Added***:

* Add `requests.tot_rate`, `connections.rate`, `connections.tot_rate`, and `requests.intercepted` ([#3797](https://github.com/DataDog/integrations-core/pull/3797))
* `collect_aggregates_only` now collects all values when set to `false` ([#3797](https://github.com/DataDog/integrations-core/pull/3797))

## 2.1.0 / 2019-05-14

***Added***:

* Adhere to code style ([#3513](https://github.com/DataDog/integrations-core/pull/3513))

## 2.0.0 / 2019-02-18 / Agent 6.10.0

***Changed***:

* Only send 'haproxy.backend_hosts' metrics for backend ([#3073](https://github.com/DataDog/integrations-core/pull/3073))
* Put service check behind a flag, false by default ([#3083](https://github.com/DataDog/integrations-core/pull/3083))

***Added***:

* Support unicode for Python 3 bindings ([#2869](https://github.com/DataDog/integrations-core/pull/2869))

## 1.4.0 / 2019-01-04 / Agent 6.9.0

***Added***:

* Support Python 3 ([#2849](https://github.com/DataDog/integrations-core/pull/2849))
* tcp scheme support for stats socket ([#2731](https://github.com/DataDog/integrations-core/pull/2731))
* Add server_address tag when available ([#2727](https://github.com/DataDog/integrations-core/pull/2727))

## 1.3.2 / 2018-11-30 / Agent 6.8.0

***Fixed***:

* Use raw string literals when \ is present ([#2465](https://github.com/DataDog/integrations-core/pull/2465))

## 1.3.1 / 2018-09-04 / Agent 6.5.0

***Fixed***:

* Make sure all checks' versions are exposed ([#1945](https://github.com/DataDog/integrations-core/pull/1945))
* Fix error in case of empty stat info ([#1944](https://github.com/DataDog/integrations-core/pull/1944))
* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 1.3.0 / 2018-06-04

***Changed***:

* Upgrade requests dependency to 2.18.4 ([#1264](https://github.com/DataDog/integrations-core/pull/1264))

***Added***:

* Add optional 'active' tag to metrics ([#1478](https://github.com/DataDog/integrations-core/pull/1478))

## 1.2.1 / 2018-02-13

***Added***:

* Adding configuration for log collection in `conf.yaml`

## 1.2.0 / 2018-02-13

***Added***:

* allows the use of custom HTTP headers when requesting stats ([#1019](https://github)com/DataDog/integrations-core/pull/1019)

## 1.1.0 / 2018-01-10

***Added***:

* Enable tagging metrics based on a user-submitted named regex ([#462](https://github)com/DataDog/integrations-core/issues/462)

## 1.0.2 / 2017-05-11

***Fixed***:

* Sanitize bogus evil CSV with with linebreak in field ([#379](https://github)com/DataDog/integrations-core/issues/379)

## 1.0.1 / 2017-04-24

***Fixed***:

* handle comma in fields ([#281](https://github)com/DataDog/integrations-core/issues/281)

## 1.0.0 / 2017-03-22

***Added***:

* adds haproxy integration.
