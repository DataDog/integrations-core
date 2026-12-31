# CHANGELOG - IBM WAS

<!-- towncrier release notes start -->

## 6.1.0 / 2026-12-22

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

## 6.0.0 / 2026-11-25

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26079](https://github.com/DataDog/integrations-core/pull/26079))

***Fixed***:

* Report the can_connect service check when the PerfServlet request times out or returns malformed XML. ([#25712](https://github.com/DataDog/integrations-core/pull/25712))
* Call malloc_trim after each run to return the parsed XML tree's per-arena free memory to the OS and curb agent memory growth. ([#26079](https://github.com/DataDog/integrations-core/pull/26079))

## 5.5.1 / 2026-04-28 / Agent 7.79.0

***Fixed***:

* Bump lxml to 6.1.0 to address CVE-2026-41066. ([#23418](https://github.com/DataDog/integrations-core/pull/23418))

## 5.5.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 5.4.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 5.3.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 5.2.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))

## 5.2.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 5.1.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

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
* Bump lxml version for py3.12 E2E tests ([#18637](https://github.com/DataDog/integrations-core/pull/18637))

## 3.3.2 / 2024-08-28 / Agent 7.57.0

***Fixed***:

* Bump lxml version to 4.9.4 ([#18244](https://github.com/DataDog/integrations-core/pull/18244))

## 3.3.1 / 2024-05-31 / Agent 7.55.0

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 3.3.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 3.2.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 3.1.1 / 2023-11-08 / Agent 7.49.1

***Fixed***:

* Fix `aarch64` compatibility of the `ibm_was` check by downgrading `lxml` to version 4.9.2 ([16080](https://github.com/DataDog/integrations-core/pull/16080))

## 3.1.0 / 2023-08-18 / Agent 7.48.0

***Added***:

* Update dependencies for Agent 7.48 ([#15585](https://github.com/DataDog/integrations-core/pull/15585))

## 3.0.0 / 2023-08-10

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 2.3.3 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 2.3.2 / 2023-01-20 / Agent 7.43.0

***Fixed***:

* Update dependencies ([#13726](https://github.com/DataDog/integrations-core/pull/13726))

## 2.3.1 / 2022-12-09 / Agent 7.42.0

***Fixed***:

* Log that we collect stats only when we in fact do collect them ([#13324](https://github.com/DataDog/integrations-core/pull/13324))

## 2.3.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))

## 2.2.0 / 2022-08-05 / Agent 7.39.0

***Security***:

* Bump `lxml` package ([#12663](https://github.com/DataDog/integrations-core/pull/12663))

***Fixed***:

* Dependency updates ([#12653](https://github.com/DataDog/integrations-core/pull/12653))

## 2.1.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Upgrade dependencies ([#11726](https://github.com/DataDog/integrations-core/pull/11726))
* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 2.0.0 / 2022-02-19 / Agent 7.35.0

***Changed***:

* Add tls_protocols_allowed option documentation ([#11251](https://github.com/DataDog/integrations-core/pull/11251))

***Added***:

* Add `pyproject.toml` file ([#11371](https://github.com/DataDog/integrations-core/pull/11371))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 1.12.1 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 1.12.0 / 2021-12-20 / Agent 7.33.0

***Security***:

* Bump lxml package ([#10904](https://github.com/DataDog/integrations-core/pull/10904))

## 1.11.1 / 2021-11-16

***Fixed***:

* Add dd_run_check and remove unused config options ([#10623](https://github.com/DataDog/integrations-core/pull/10623))

## 1.11.0 / 2021-11-13

***Added***:

* Add runtime configuration validation ([#8936](https://github.com/DataDog/integrations-core/pull/8936))
* Update dependencies ([#10580](https://github.com/DataDog/integrations-core/pull/10580))

## 1.10.1 / 2021-10-12 / Agent 7.32.0

***Fixed***:

* Bump base package requirements ([#10390](https://github.com/DataDog/integrations-core/pull/10390))

## 1.10.0 / 2021-10-04

***Added***:

* Sync configs with new option and bump base requirement ([#10315](https://github.com/DataDog/integrations-core/pull/10315))
* Change status warning to debug log ([#10278](https://github.com/DataDog/integrations-core/pull/10278))
* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))

***Fixed***:

* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))
* Add server as generic tag ([#10100](https://github.com/DataDog/integrations-core/pull/10100))

## 1.9.0 / 2021-04-19 / Agent 7.28.0

***Security***:

* Upgrade lxml python package ([#9173](https://github.com/DataDog/integrations-core/pull/9173))

## 1.8.2 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 1.8.1 / 2020-12-23 / Agent 7.25.0

***Fixed***:

* Bump lxml to 4.6.2 ([#8249](https://github.com/DataDog/integrations-core/pull/8249))

## 1.8.0 / 2020-12-11

***Added***:

* Refactor to only parse configuration once ([#8025](https://github.com/DataDog/integrations-core/pull/8025))
* Add config specs ([#8024](https://github.com/DataDog/integrations-core/pull/8024))

## 1.7.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Add note about warning concurrency ([#6967](https://github.com/DataDog/integrations-core/pull/6967))

## 1.6.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Upgrade lxml to 4.5.0 ([#6661](https://github.com/DataDog/integrations-core/pull/6661))
* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.5.1 / 2020-04-04 / Agent 7.19.0

***Fixed***:

* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))

## 1.5.0 / 2020-01-13 / Agent 7.17.0

***Added***:

* Use lazy logging format ([#5377](https://github.com/DataDog/integrations-core/pull/5377))

## 1.4.0 / 2019-12-02 / Agent 7.16.0

***Added***:

* Add auth type to RequestsWrapper ([#4708](https://github.com/DataDog/integrations-core/pull/4708))

## 1.3.1 / 2019-10-17 / Agent 6.15.0

***Fixed***:

* Fix character casing logic for custom_queries_units_gauge option ([#4796](https://github.com/DataDog/integrations-core/pull/4796))

## 1.3.0 / 2019-10-11

***Added***:

* Add an option for custom count with units ([#4628](https://github.com/DataDog/integrations-core/pull/4628))

## 1.2.3 / 2019-09-23

***Fixed***:

* Don't assume nested tags exist ([#4605](https://github.com/DataDog/integrations-core/pull/4605))

## 1.2.2 / 2019-09-02 / Agent 6.14.0

***Fixed***:

* Fix bug where multinode clusters would report wrong server/node tag combination and duplicate metric values ([#4491](https://github.com/DataDog/integrations-core/pull/4491))

## 1.2.1 / 2019-08-30

***Fixed***:

* Update class signature to support the RequestsWrapper ([#4469](https://github.com/DataDog/integrations-core/pull/4469))

## 1.2.0 / 2019-08-02

***Added***:

* Update metric type for JVM Metrics ([#4085](https://github.com/DataDog/integrations-core/pull/4085))

## 1.1.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Use request wrapper ([#3650](https://github.com/DataDog/integrations-core/pull/3650))
* Adhere to code style ([#3520](https://github.com/DataDog/integrations-core/pull/3520))

## 1.0.0 / 2019-02-20 / Agent 6.10.0

***Added***:

* Create IBM WAS Integration ([#2846](https://github.com/DataDog/integrations-core/pull/2846))
