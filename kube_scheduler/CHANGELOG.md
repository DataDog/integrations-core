# CHANGELOG - Kube_scheduler

<!-- towncrier release notes start -->

## 8.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26243](https://github.com/DataDog/integrations-core/pull/26243))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26243](https://github.com/DataDog/integrations-core/pull/26243))

***Fixed***:

* Detect the health and SLI endpoints on the first check run, after `possible_prometheus_urls` is resolved and the config provider is known. ([#26414](https://github.com/DataDog/integrations-core/pull/26414))

## 7.4.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Improve descriptions ([#23047](https://github.com/DataDog/integrations-core/pull/23047))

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
* Fix schema issue on `ignore_metrics_by_labels` field ([#21583](https://github.com/DataDog/integrations-core/pull/21583))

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

## 4.10.1 / 2024-05-31 / Agent 7.55.0

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 4.10.0 / 2024-03-22 / Agent 7.53.0

***Added***:

* Support new scheduler_pod_scheduling_sli_duration_seconds metric ([#17110](https://github.com/DataDog/integrations-core/pull/17110))

## 4.9.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 4.8.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 4.7.1 / 2023-10-11 / Agent 7.49.0

***Fixed***:

* Update kube_scheduler SLI metrics implementation for consistency across components ([#15929](https://github.com/DataDog/integrations-core/pull/15929))

## 4.7.0 / 2023-09-29

***Added***:

* Add goroutine_by_scheduling_operation metric to kube_scheduler check ([#15697](https://github.com/DataDog/integrations-core/pull/15697))
* Add support for kube_scheduler SLI metrics ([#15731](https://github.com/DataDog/integrations-core/pull/15731))

## 4.6.1 / 2023-08-18 / Agent 7.48.0

***Fixed***:

* Update datadog-checks-base dependency version to 32.6.0 ([#15604](https://github.com/DataDog/integrations-core/pull/15604))

## 4.6.0 / 2023-08-10

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 4.5.1 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 4.5.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))

## 4.4.0 / 2022-08-05 / Agent 7.39.0

***Added***:

* Add pending pods metrics for kube_scheduler ([#12673](https://github.com/DataDog/integrations-core/pull/12673))
* Add queue.incoming_pods metric ([#12674](https://github.com/DataDog/integrations-core/pull/12674))

***Fixed***:

* Re-add preemption victims metric as histogram ([#12659](https://github.com/DataDog/integrations-core/pull/12659))
* Re-add missing metric: pod_preemption.attempts ([#12656](https://github.com/DataDog/integrations-core/pull/12656))
* Re-add missing metric: rest_client_request_duration_seconds ([#12636](https://github.com/DataDog/integrations-core/pull/12636))

## 4.3.0 / 2022-06-27 / Agent 7.38.0

***Added***:

* Add new scheduling metrics available in k8s v1.23+ ([#12111](https://github.com/DataDog/integrations-core/pull/12111))

## 4.2.0 / 2022-05-15 / Agent 7.37.0

***Added***:

* Support dynamic bearer tokens (Bound Service Account Token Volume) ([#11915](https://github.com/DataDog/integrations-core/pull/11915))

## 4.1.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 4.0.0 / 2022-02-19 / Agent 7.35.0

***Changed***:

* Add tls_protocols_allowed option documentation ([#11251](https://github.com/DataDog/integrations-core/pull/11251))

***Added***:

* Add `pyproject.toml` file ([#11385](https://github.com/DataDog/integrations-core/pull/11385))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 3.0.2 / 2022-01-21 / Agent 7.34.0

***Fixed***:

* Fix license header dates in autogenerated files ([#11187](https://github.com/DataDog/integrations-core/pull/11187))
* Do not validate ssl certificate by default with auto_conf ([#11179](https://github.com/DataDog/integrations-core/pull/11179))

## 3.0.1 / 2022-01-18

***Fixed***:

* Fix the type of `bearer_token_auth` ([#11144](https://github.com/DataDog/integrations-core/pull/11144))

## 3.0.0 / 2022-01-08

***Changed***:

* Update the default value of the `bearer_token` parameter to send the bearer token only to secure https endpoints by default ([#10709](https://github.com/DataDog/integrations-core/pull/10709))

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 2.2.0 / 2021-11-13 / Agent 7.33.0

***Added***:

* Document new include_labels option ([#10617](https://github.com/DataDog/integrations-core/pull/10617))
* Document new use_process_start_time option ([#10601](https://github.com/DataDog/integrations-core/pull/10601))

## 2.1.1 / 2021-10-08 / Agent 7.32.0

***Fixed***:

* fix kube scheduler config ([#10382](https://github.com/DataDog/integrations-core/pull/10382))

## 2.1.0 / 2021-10-04

***Added***:

* Add runtime configuration validation ([#8945](https://github.com/DataDog/integrations-core/pull/8945))
* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))

***Fixed***:

* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 2.0.1 / 2021-08-25 / Agent 7.31.0

***Fixed***:

* Correctly use SSL options for health checks ([#9977](https://github.com/DataDog/integrations-core/pull/9977))

## 2.0.0 / 2021-08-22

***Changed***:

* Add service check for K8s API Server components ([#9773](https://github.com/DataDog/integrations-core/pull/9773))

## 1.9.0 / 2021-07-12 / Agent 7.30.0

***Added***:

* Fix auto-discovery for latest versions on Kubernetes ([#9574](https://github.com/DataDog/integrations-core/pull/9574))

## 1.8.0 / 2021-05-28 / Agent 7.29.0

***Added***:

* Support "ignore_tags" configuration ([#9392](https://github.com/DataDog/integrations-core/pull/9392))

## 1.7.0 / 2021-03-07 / Agent 7.27.0

***Added***:

* Add support for Kubernetes leader election based on Lease objects ([#8535](https://github.com/DataDog/integrations-core/pull/8535))

***Fixed***:

* Bump base package requirement ([#8770](https://github.com/DataDog/integrations-core/pull/8770))

## 1.6.1 / 2021-01-25 / Agent 7.26.0

***Fixed***:

* Update prometheus_metrics_prefix documentation ([#8236](https://github.com/DataDog/integrations-core/pull/8236))

## 1.6.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Sync openmetrics config specs with new option ignore_metrics_by_labels ([#7823](https://github.com/DataDog/integrations-core/pull/7823))
* Add ability to dynamically get authentication information ([#7660](https://github.com/DataDog/integrations-core/pull/7660))

## 1.5.0 / 2020-09-21 / Agent 7.23.0

***Added***:

* Add kube_scheduler config spec ([#7614](https://github.com/DataDog/integrations-core/pull/7614))

## 1.4.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.3.1 / 2020-04-04 / Agent 7.19.0

***Fixed***:

* Update deprecated imports ([#6088](https://github.com/DataDog/integrations-core/pull/6088))

## 1.3.0 / 2020-02-22 / Agent 7.18.0

***Added***:

* Add auto_conf.yaml files ([#5678](https://github.com/DataDog/integrations-core/pull/5678))

***Fixed***:

* Fix metric validation ([#5581](https://github.com/DataDog/integrations-core/pull/5581))

## 1.2.0 / 2020-01-13 / Agent 7.17.0

***Added***:

* Make OpenMetrics use the RequestsWrapper ([#5414](https://github.com/DataDog/integrations-core/pull/5414))

***Fixed***:

* Move unit conversion helpers to openmetrics mixin ([#5364](https://github.com/DataDog/integrations-core/pull/5364))
* Correct conversions from microseconds to seconds ([#5354](https://github.com/DataDog/integrations-core/pull/5354))

## 1.1.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Adhere to code style ([#3530](https://github.com/DataDog/integrations-core/pull/3530))

## 1.0.0 / 2019-03-29 / Agent 6.11.0

***Added***:

* Added kube_scheduler check ([#3371](https://github.com/DataDog/integrations-core/pull/3371))
