# CHANGELOG - Flink

<!-- towncrier release notes start -->

## 4.0.1 / 2026-12-22

***Fixed***:

* Document the `target_info` option in the configuration example. ([#26208](https://github.com/DataDog/integrations-core/pull/26208))

## 4.0.0 / 2026-11-25

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Fixed***:

* Add the `collect_histograms_as_distributions` option to the configuration example and config models. ([#25590](https://github.com/DataDog/integrations-core/pull/25590))

## 3.4.1 / 2026-10-29 / Agent 7.86.0

***Fixed***:

* Submit Flink Counter metrics (`numRecordsIn`, `numRecordsOut`, etc.) as `count` instead of `gauge` in the OpenMetrics-based collection mode. ([#24740](https://github.com/DataDog/integrations-core/pull/24740))

## 3.4.0 / 2026-08-05 / Agent 7.83.0

***Added***:

* Add container-based config discovery support. ([#24485](https://github.com/DataDog/integrations-core/pull/24485))

***Fixed***:

* Require `datadog-checks-base>=37.41.0` since config discovery relies on it. ([#24545](https://github.com/DataDog/integrations-core/pull/24545))

## 3.3.0 / 2026-07-08 / Agent 7.82.0

***Added***:

* Add OpenMetrics-based collection mode that scrapes Flink's flink-metrics-prometheus reporter, as an alternative to the existing Datadog HTTP Reporter push-based mode. Keeps the Datadog API key with the Agent rather than in Flink configuration, making the integration usable in GitOps/Kubernetes deployments where flink-conf.yaml is mounted read-only from a ConfigMap. ([#23857](https://github.com/DataDog/integrations-core/pull/23857))

## 3.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 3.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 3.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

## 2.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 1.5.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump Python version from py3.9 to py3.11 ([#16302](https://github.com/DataDog/integrations-core/pull/16302))

## 1.4.1 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 1.4.0 / 2022-02-19 / Agent 7.35.0

***Added***:

* Add `pyproject.toml` file ([#11350](https://github.com/DataDog/integrations-core/pull/11350))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 1.3.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

## 1.2.2 / 2020-08-10 / Agent 7.22.0

***Fixed***:

* Update logs config service field to optional ([#7209](https://github.com/DataDog/integrations-core/pull/7209))

## 1.2.1 / 2020-06-29 / Agent 7.21.0

***Fixed***:

* Fix template specs typos ([#6912](https://github.com/DataDog/integrations-core/pull/6912))

## 1.2.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.1.0 / 2020-04-04 / Agent 7.19.0

***Added***:

* Add config spec support for logs-only integrations ([#5932](https://github.com/DataDog/integrations-core/pull/5932))

***Fixed***:

* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))

## 1.0.1 / 2020-02-28 / Agent 7.18.0

***Fixed***:

* Remove instances from flink conf.yaml ([#5912](https://github.com/DataDog/integrations-core/pull/5912))

## 1.0.0 / 2020-02-21

***Added***:

* Add flink integration ([#5613](https://github.com/DataDog/integrations-core/pull/5613))
