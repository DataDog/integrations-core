# CHANGELOG - Harbor

<!-- towncrier release notes start -->

## 7.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

## 6.4.1 / 2026-05-14 / Agent 7.80.0

***Fixed***:

* Remove the default auto configuration that used literal placeholder credentials. ([#23595](https://github.com/DataDog/integrations-core/pull/23595))

## 6.4.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 6.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 6.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 6.1.1 / 2025-10-31 / Agent 7.73.0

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

## 3.2.2 / 2024-05-31 / Agent 7.55.0

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 3.2.1 / 2024-03-22 / Agent 7.53.0

***Fixed***:

* Add missing custom tags to the `can_connect` service check ([#17194](https://github.com/DataDog/integrations-core/pull/17194))

## 3.2.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 3.1.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 3.0.0 / 2023-09-29 / Agent 7.49.0

***Removed***:

* Remove support for harbor < 1.10 ([#15634](https://github.com/DataDog/integrations-core/pull/15634))

## 2.3.1 / 2023-08-18 / Agent 7.48.0

***Fixed***:

* Update datadog-checks-base dependency version to 32.6.0 ([#15604](https://github.com/DataDog/integrations-core/pull/15604))

## 2.3.0 / 2023-08-10

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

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

* Add `pyproject.toml` file ([#11359](https://github.com/DataDog/integrations-core/pull/11359))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 1.11.1 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 1.11.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))

***Fixed***:

* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 1.10.0 / 2021-09-17

***Added***:

* Support v2 system volumes api  ([#10133](https://github.com/DataDog/integrations-core/pull/10133))
* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

## 1.9.1 / 2021-08-22 / Agent 7.31.0

***Fixed***:

* Fix typos in log lines ([#9907](https://github.com/DataDog/integrations-core/pull/9907))

## 1.9.0 / 2021-05-28 / Agent 7.29.0

***Added***:

* Add runtime configuration validation ([#8925](https://github.com/DataDog/integrations-core/pull/8925))

## 1.8.1 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 1.8.0 / 2021-01-04 / Agent 7.26.0

***Added***:

* Support v2 ([#8269](https://github.com/DataDog/integrations-core/pull/8269))

## 1.7.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Add config spec ([#7845](https://github.com/DataDog/integrations-core/pull/7845))

## 1.6.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Add note about warning concurrency ([#6967](https://github.com/DataDog/integrations-core/pull/6967))

## 1.5.0 / 2020-06-23

***Added***:

* Add status check for Harbor's read-only status ([#6917](https://github.com/DataDog/integrations-core/pull/6917)) Thanks [bksteiny](https://github.com/bksteiny).

## 1.4.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.3.1 / 2020-02-25 / Agent 7.18.0

***Fixed***:

* Update base dependency for harbor ([#5841](https://github.com/DataDog/integrations-core/pull/5841))

## 1.3.0 / 2020-01-15 / Agent 7.17.0

***Added***:

* Refactor authentication to add support for Harbor 1.9 and 1.10 ([#5468](https://github.com/DataDog/integrations-core/pull/5468))

## 1.2.0 / 2019-12-02 / Agent 7.16.0

***Added***:

* Add auth type to RequestsWrapper ([#4708](https://github.com/DataDog/integrations-core/pull/4708))

## 1.1.0 / 2019-08-24 / Agent 6.14.0

***Added***:

* Fix up doc and conf ([#4358](https://github.com/DataDog/integrations-core/pull/4358))

***Fixed***:

* Update __init__ method params ([#4243](https://github.com/DataDog/integrations-core/pull/4243))

## 1.0.0 / 2019-07-11

***Added***:

* Harbor - New integration ([#3799](https://github.com/DataDog/integrations-core/pull/3799))
