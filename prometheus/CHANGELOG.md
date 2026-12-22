# CHANGELOG - Prometheus

<!-- towncrier release notes start -->

## 7.0.0 / 2026-11-25 / Agent 7.87.0

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

## 6.4.0 / 2026-08-05 / Agent 7.83.0

***Security***:

* Expand the set of configuration fields protected behind integration security settings. ([#24646](https://github.com/DataDog/integrations-core/pull/24646))

## 6.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 6.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 6.1.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Fix support of common instance options and fix indentation of `conf.yaml.example` file. ([#21584](https://github.com/DataDog/integrations-core/pull/21584))

## 6.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 6.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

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

## 3.6.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 3.5.1 / 2023-08-18 / Agent 7.48.0

***Fixed***:

* Update datadog-checks-base dependency version to 32.6.0 ([#15604](https://github.com/DataDog/integrations-core/pull/15604))

## 3.5.0 / 2023-08-10

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 3.4.1 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 3.4.0 / 2022-02-19 / Agent 7.35.0

***Added***:

* Add `pyproject.toml` file ([#11421](https://github.com/DataDog/integrations-core/pull/11421))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 3.3.1 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 3.3.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 3.2.1 / 2020-04-04 / Agent 7.19.0

***Fixed***:

* Update prometheus_client ([#6200](https://github.com/DataDog/integrations-core/pull/6200))
* Update deprecated imports ([#6088](https://github.com/DataDog/integrations-core/pull/6088))

## 3.2.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Adhere to code style ([#3560](https://github.com/DataDog/integrations-core/pull/3560))

***Fixed***:

* Fix type override values in example config ([#3717](https://github.com/DataDog/integrations-core/pull/3717))

## 3.1.0 / 2019-02-18 / Agent 6.10.0

***Added***:

* Support Python 3 ([#3048](https://github.com/DataDog/integrations-core/pull/3048))

## 3.0.1 / 2019-01-04 / Agent 6.9.0

***Fixed***:

* Added crucial words to make sentence clearer ([#2811][1]) Thanks [someword][2].
* Change the prometheus example to use prometheus_url ([#2790][3]) Thanks [someword][2].

## 3.0.0 / 2018-10-12 / Agent 6.6.0

***Changed***:

* Change default prometheus metric limit to 2000 ([#2248][4])

***Fixed***:

* Temporarily increase the limit of prometheus metrics sent for 6.5 ([#2214][5])

## 2.0.0 / 2018-09-04 / Agent 6.5.0

***Changed***:

* Bump prometheus client library to 0.3.0 ([#1866][8])

***Added***:

* Limit Prometheus/OpenMetrics checks to 2000 metrics per run by default ([#2093][6])
* Make HTTP request timeout configurable in prometheus checks ([#1790][9])

***Fixed***:

* Make sure all checks' versions are exposed ([#1945][7])
* Add data files to the wheel package ([#1727][10])

## 1.0.0/ 2018-03-23

***Added***:

* adds prometheus integration.

[1]: https://github.com/DataDog/integrations-core/pull/2811
[2]: https://github.com/someword
[3]: https://github.com/DataDog/integrations-core/pull/2790
[4]: https://github.com/DataDog/integrations-core/pull/2248
[5]: https://github.com/DataDog/integrations-core/pull/2214
[6]: https://github.com/DataDog/integrations-core/pull/2093
[7]: https://github.com/DataDog/integrations-core/pull/1945
[8]: https://github.com/DataDog/integrations-core/pull/1866
[9]: https://github.com/DataDog/integrations-core/pull/1790
[10]: https://github.com/DataDog/integrations-core/pull/1727
