# CHANGELOG - etcd

<!-- towncrier release notes start -->

## 10.0.0 / 2026-11-25 / Agent 7.87.0

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

## 9.5.0 / 2026-09-02 / Agent 7.84.0

***Added***:

* Add support for more metrics. ([#24466](https://github.com/DataDog/integrations-core/pull/24466))

## 9.4.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 9.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 9.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 9.1.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))
* Fix schema issue on `ignore_metrics_by_labels` field ([#21583](https://github.com/DataDog/integrations-core/pull/21583))

## 9.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 9.0.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 9.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

## 8.1.0 / 2025-01-16 / Agent 7.63.0

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 8.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 7.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 6.2.2 / 2024-07-05 / Agent 7.56.0

***Fixed***:

* Fix prometheus entry ([#17878](https://github.com/DataDog/integrations-core/pull/17878))

## 6.2.1 / 2024-05-31 / Agent 7.55.0

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 6.2.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 6.1.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 6.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 5.0.0 / 2023-07-10 / Agent 7.47.0

***Changed***:

* Drop support for etcd < v3.4 ([#14698](https://github.com/DataDog/integrations-core/pull/14698))

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 4.0.0 / 2023-05-26 / Agent 7.46.0

***Changed***:

* Update etcd leader check to use v3 endpoint instead of v3alpha ([#14459](https://github.com/DataDog/integrations-core/pull/14459)) Thanks [kennydo](https://github.com/kennydo).

***Fixed***:

* Add DEFAULT_METRIC_LIMIT for OpenMetrics-based checks ([#14527](https://github.com/DataDog/integrations-core/pull/14527))

## 3.3.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))
* Add missing etcd metrics ([#12715](https://github.com/DataDog/integrations-core/pull/12715))

## 3.2.0 / 2022-05-15 / Agent 7.37.0

***Added***:

* Support dynamic bearer tokens (Bound Service Account Token Volume) ([#11915](https://github.com/DataDog/integrations-core/pull/11915))

## 3.1.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 3.0.0 / 2022-02-19 / Agent 7.35.0

***Changed***:

* Add tls_protocols_allowed option documentation ([#11251](https://github.com/DataDog/integrations-core/pull/11251))

***Added***:

* Add `pyproject.toml` file ([#11347](https://github.com/DataDog/integrations-core/pull/11347))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 2.9.3 / 2022-01-21 / Agent 7.34.0

***Fixed***:

* Fix license header dates in autogenerated files ([#11187](https://github.com/DataDog/integrations-core/pull/11187))

## 2.9.2 / 2022-01-18

***Fixed***:

* Fix the type of `bearer_token_auth` ([#11144](https://github.com/DataDog/integrations-core/pull/11144))

## 2.9.1 / 2022-01-08

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 2.9.0 / 2021-11-13 / Agent 7.33.0

***Added***:

* Document new include_labels option ([#10617](https://github.com/DataDog/integrations-core/pull/10617))
* Document new use_process_start_time option ([#10601](https://github.com/DataDog/integrations-core/pull/10601))

***Fixed***:

* Update mapping of deprecated metrics in etcd 3.5.0 ([#10209](https://github.com/DataDog/integrations-core/pull/10209)) Thanks [csmartins](https://github.com/csmartins).

## 2.8.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Add runtime configuration validation ([#8913](https://github.com/DataDog/integrations-core/pull/8913))
* Fix auto-discovery for latest versions on Kubernetes ([#9578](https://github.com/DataDog/integrations-core/pull/9578))
* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))

***Fixed***:

* Bump base package dependency ([#10218](https://github.com/DataDog/integrations-core/pull/10218))
* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 2.7.1 / 2021-07-12 / Agent 7.30.0

***Fixed***:

* etcd signature ([#9551](https://github.com/DataDog/integrations-core/pull/9551))

## 2.7.0 / 2021-05-28 / Agent 7.29.0

***Added***:

* Support "ignore_tags" configuration ([#9392](https://github.com/DataDog/integrations-core/pull/9392))

## 2.6.1 / 2021-01-25 / Agent 7.26.0

***Fixed***:

* Update prometheus_metrics_prefix documentation ([#8236](https://github.com/DataDog/integrations-core/pull/8236))

## 2.6.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Sync openmetrics config specs with new option ignore_metrics_by_labels ([#7823](https://github.com/DataDog/integrations-core/pull/7823))
* Add config specs ([#7850](https://github.com/DataDog/integrations-core/pull/7850))

## 2.5.0 / 2020-09-21 / Agent 7.23.0

***Added***:

* Add support for etcd logs ([#7431](https://github.com/DataDog/integrations-core/pull/7431))

## 2.4.1 / 2020-08-10 / Agent 7.22.0

***Fixed***:

* Update ntlm_domain example ([#7118](https://github.com/DataDog/integrations-core/pull/7118))

## 2.4.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Add note about warning concurrency ([#6967](https://github.com/DataDog/integrations-core/pull/6967))

## 2.3.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 2.2.1 / 2020-02-22 / Agent 7.18.0

***Fixed***:

* Update auto_conf yaml to default to preview ([#5661](https://github.com/DataDog/integrations-core/pull/5661))

## 2.2.0 / 2020-01-13 / Agent 7.17.0

***Added***:

* Use lazy logging format ([#5377](https://github.com/DataDog/integrations-core/pull/5377))

## 2.1.0 / 2019-11-06 / Agent 7.16.0

***Added***:

* Add version metadata ([#4950](https://github.com/DataDog/integrations-core/pull/4950))
* Add auth type to RequestsWrapper ([#4708](https://github.com/DataDog/integrations-core/pull/4708))

***Fixed***:

* Add ssl config options necessary for Openmetrics base ([#4951](https://github.com/DataDog/integrations-core/pull/4951))

## 2.0.1 / 2019-10-16 / Agent 6.15.0

***Fixed***:

* Set use_preview to True in init as well ([#4792](https://github.com/DataDog/integrations-core/pull/4792))

## 2.0.0 / 2019-10-11

***Changed***:

* Etcd uses V3 preview by default ([#4656](https://github.com/DataDog/integrations-core/pull/4656))

***Added***:

* Add option to override KRB5CCNAME env var ([#4578](https://github.com/DataDog/integrations-core/pull/4578))

## 1.9.0 / 2019-08-24 / Agent 6.14.0

***Added***:

* Add requests wrapper to etcd ([#4323](https://github.com/DataDog/integrations-core/pull/4323))

## 1.8.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Adhere to code style ([#3505](https://github.com/DataDog/integrations-core/pull/3505))

## 1.7.0 / 2019-02-18 / Agent 6.10.0

***Added***:

* Make `is_leader` tag optional ([#3114](https://github.com/DataDog/integrations-core/pull/3114))

***Fixed***:

* Use alpha grpc gateway endpoint ([#3125](https://github.com/DataDog/integrations-core/pull/3125))

## 1.6.1 / 2019-01-04 / Agent 6.9.0

***Fixed***:

* Postpone deprecation warning to 6.10 ([#2844](https://github.com/DataDog/integrations-core/pull/2844))
* Fix indentation for end of .example file ([#2843](https://github.com/DataDog/integrations-core/pull/2843))

## 1.6.0 / 2018-11-07 / Agent 6.8.0

***Added***:

* Add support for ETCD v3 API, begin deprecation of ETCD < v3 ([#2506](https://github.com/DataDog/integrations-core/pull/2506))

## 1.5.1 / 2018-09-04 / Agent 6.5.0

***Fixed***:

* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 1.5.0 / 2018-06-13 / Agent 6.4.0

***Added***:

* Package `auto_conf.yaml` for appropriate integrations ([#1664](https://github.com/DataDog/integrations-core/pull/1664))

## 1.4.0 / 2018-05-11

***Added***:

* Hardcode the 2379 port in the Autodiscovery template ([#1444](https://github.com/DataDog/integrations-core/pull/1444) for more information)

***Fixed***:

* Get the right metrics depending on the instance state ([#1348](https://github.com/DataDog/integrations-core/issues/1348))

## 1.3.0 / 2018-01-10

***Added***:

* Add a Service Check to report whether a member node is healty or not ([#917](https://github.com/DataDog/integrations-core/issues/917), thanks [@stensonb](https://github.com/stensonb))

## 1.2.0 / 2017-11-21

***Added***:

* Update auto_conf template to support agent 6 and 5.20+ ([#860](https://github)com/DataDog/integrations-core/issues/860)

## 1.1.0 / 2017-10-10

***Added***:

* Updates the Service Check tag to only use the base URL ([#736](https://github.com/DataDog/integrations-core/issues/736))

## 1.0.0 / 2017-03-22

***Added***:

* adds etcd integration.
