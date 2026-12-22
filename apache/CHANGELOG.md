# CHANGELOG - apache

<!-- towncrier release notes start -->

## 8.0.0 / 2026-11-25 / Agent 7.87.0

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

## 7.5.0 / 2026-05-14 / Agent 7.80.0

***Added***:

* Adding troubleshooting doc link for Apache integration ([#22968](https://github.com/DataDog/integrations-core/pull/22968))

***Fixed***:

* Re-order configuration fields by usage frequency. ([#23277](https://github.com/DataDog/integrations-core/pull/23277))

## 7.4.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Polish fleet-configurable spec descriptions. ([#22967](https://github.com/DataDog/integrations-core/pull/22967))

## 7.4.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 7.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 7.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 7.1.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))
* Slight reorganization of config params for better visibility ([#21742](https://github.com/DataDog/integrations-core/pull/21742))

## 7.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 7.0.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 7.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

## 6.1.0 / 2025-01-16 / Agent 7.63.0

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

## 4.5.1 / 2024-05-31 / Agent 7.55.0

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 4.5.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 4.4.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 4.3.1 / 2023-08-18 / Agent 7.48.0

***Fixed***:

* Update datadog-checks-base dependency version to 32.6.0 ([#15604](https://github.com/DataDog/integrations-core/pull/15604))

## 4.3.0 / 2023-08-10

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 4.2.2 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 4.2.1 / 2023-04-14 / Agent 7.45.0

***Fixed***:

* Fix a typo in the `disable_generic_tags` option description ([#14246](https://github.com/DataDog/integrations-core/pull/14246))

## 4.2.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))

## 4.1.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 4.0.0 / 2022-02-19 / Agent 7.35.0

***Changed***:

* Add tls_protocols_allowed option documentation ([#11251](https://github.com/DataDog/integrations-core/pull/11251))

***Added***:

* Add `pyproject.toml` file ([#11315](https://github.com/DataDog/integrations-core/pull/11315))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 3.0.0 / 2022-01-08 / Agent 7.34.0

***Changed***:

* Add `server` default group for all monitor special cases ([#10976](https://github.com/DataDog/integrations-core/pull/10976))

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 2.0.0 / 2021-10-04 / Agent 7.32.0

***Changed***:

* Add disable generic tags options to apache ([#10277](https://github.com/DataDog/integrations-core/pull/10277))

***Added***:

* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))
* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

***Fixed***:

* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 1.17.0 / 2021-06-09 / Agent 7.30.0

***Added***:

* Added metrics from the apache scoreboard ([#9355](https://github.com/DataDog/integrations-core/pull/9355)) Thanks [daanleenders](https://github.com/daanleenders).

## 1.16.0 / 2021-04-19 / Agent 7.28.0

***Added***:

* Add runtime configuration validation ([#8885](https://github.com/DataDog/integrations-core/pull/8885))

## 1.15.1 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 1.15.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Add ability to dynamically get authentication information ([#7660](https://github.com/DataDog/integrations-core/pull/7660))
* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

## 1.14.0 / 2020-09-21 / Agent 7.23.0

***Added***:

* Add RequestsWrapper option to support UTF-8 for basic auth ([#7441](https://github.com/DataDog/integrations-core/pull/7441))

***Fixed***:

* Fix style for the latest release of Black ([#7438](https://github.com/DataDog/integrations-core/pull/7438))
* Update proxy section in conf.yaml ([#7336](https://github.com/DataDog/integrations-core/pull/7336))

## 1.13.1 / 2020-08-10 / Agent 7.22.0

***Fixed***:

* Update logs config service field to optional ([#7209](https://github.com/DataDog/integrations-core/pull/7209))
* DOCS-838 Template wording ([#7038](https://github.com/DataDog/integrations-core/pull/7038))
* Update ntlm_domain example ([#7118](https://github.com/DataDog/integrations-core/pull/7118))

## 1.13.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Add note about warning concurrency ([#6967](https://github.com/DataDog/integrations-core/pull/6967))

***Fixed***:

* Fix template specs typos ([#6912](https://github.com/DataDog/integrations-core/pull/6912))

## 1.12.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.11.1 / 2020-04-07 / Agent 7.19.0

***Fixed***:

* Add `kerberos_cache` to HTTP config options ([#6279](https://github.com/DataDog/integrations-core/pull/6279))

## 1.11.0 / 2020-04-04

***Added***:

* Add option to set SNI hostname via the `Host` header for RequestsWrapper ([#5833](https://github.com/DataDog/integrations-core/pull/5833))

***Fixed***:

* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))

## 1.10.1 / 2020-02-25 / Agent 7.18.0

***Fixed***:

* Update datadog_checks_base dependencies ([#5846](https://github.com/DataDog/integrations-core/pull/5846))

## 1.10.0 / 2020-02-22

***Added***:

* Add `service` option to default configuration ([#5805](https://github.com/DataDog/integrations-core/pull/5805))

## 1.9.5 / 2020-01-17 / Agent 7.17.0

***Fixed***:

* Add support for full server version ([#5484](https://github.com/DataDog/integrations-core/pull/5484))

## 1.9.4 / 2019-12-26

***Fixed***:

* Don't ship incomplete config spec ([#5338](https://github.com/DataDog/integrations-core/pull/5338))

## 1.9.3 / 2019-12-24

***Fixed***:

* Fix version metadata submitted twice ([#5325](https://github.com/DataDog/integrations-core/pull/5325))

## 1.9.2 / 2019-12-20 / Agent 7.16.1

***Fixed***:

* Fix version collection again ([#5252](https://github.com/DataDog/integrations-core/pull/5252))

## 1.9.1 / 2019-12-04 / Agent 7.16.0

***Fixed***:

* Fix version collection ([#5144](https://github.com/DataDog/integrations-core/pull/5144))

## 1.9.0 / 2019-12-02

***Added***:

* Standardize logging format ([#4899](https://github.com/DataDog/integrations-core/pull/4899))
* Add auth type to RequestsWrapper ([#4708](https://github.com/DataDog/integrations-core/pull/4708))
* Submit version metadata ([#4818](https://github.com/DataDog/integrations-core/pull/4818))

## 1.8.0 / 2019-10-11 / Agent 6.15.0

***Added***:

* Add option to override KRB5CCNAME env var ([#4578](https://github.com/DataDog/integrations-core/pull/4578))

## 1.7.1 / 2019-08-30 / Agent 6.14.0

***Fixed***:

* Update class signature to support the RequestsWrapper ([#4469](https://github.com/DataDog/integrations-core/pull/4469))

## 1.7.0 / 2019-08-24

***Added***:

* Add support for proxy options ([#3362](https://github.com/DataDog/integrations-core/pull/3362))

## 1.6.0 / 2019-05-02 / Agent 6.12.0

***Added***:

* Add option to Suppress `InsecureRequestWarning` when disable_ssl_validation is set ([#2475](https://github.com/DataDog/integrations-core/pull/2475))

## 1.5.0 / 2019-03-29 / Agent 6.11.0

***Added***:

* Adhere to code style ([#3322](https://github.com/DataDog/integrations-core/pull/3322))

## 1.4.0 / 2018-11-30 / Agent 6.8.0

***Added***:

* Add python3 support ([#2497](https://github.com/DataDog/integrations-core/pull/2497))

## 1.3.1 / 2018-09-04 / Agent 6.5.0

***Fixed***:

* Make sure all checks' versions are exposed ([#1945](https://github.com/DataDog/integrations-core/pull/1945))
* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 1.3.0 / 2018-06-07

***Added***:

* Package `auto_conf.yaml` for appropriate integrations ([#1664](https://github.com/DataDog/integrations-core/pull/1664))

## 1.2.0 / 2018-03-23

***Added***:

* Add custom tag to service check.

## 1.1.2 / 2018-02-28

***Fixed***:

* revert metric collection fix for `bytes_per_s` and `request_per_s` ([#1145](https://github.com/DataDog/integrations-core/issues/1145))

## 1.1.1 / 2018-02-13

***Added***:

* Adding configuration for log collection in `conf.yaml`.

***Fixed***:

* fixes metric collection for `bytes_per_s` and `request_per_s` ([#1071](https://github.com/DataDog/integrations-core/issues/1071))

## 1.1.0 / 2017-11-21

***Added***:

* Update auto_conf template to support agent 6 and 5.20+ ([#860](https://github)com/DataDog/integrations-core/issues/860)

## 1.0.0 / 2017-03-22

***Added***:

* adds apache integration.
