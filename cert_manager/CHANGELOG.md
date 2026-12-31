# CHANGELOG - cert_manager

<!-- towncrier release notes start -->

## 7.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26227](https://github.com/DataDog/integrations-core/pull/26227))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26227](https://github.com/DataDog/integrations-core/pull/26227))

***Fixed***:

* Document the `target_info` option in the configuration example. ([#26208](https://github.com/DataDog/integrations-core/pull/26208))

## 6.4.2 / 2026-11-25

***Fixed***:

* Add the `collect_histograms_as_distributions` option to the configuration example and config models. ([#25590](https://github.com/DataDog/integrations-core/pull/25590))

## 6.4.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Improve descriptions ([#23047](https://github.com/DataDog/integrations-core/pull/23047))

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

## 5.3.0 / 2025-03-19 / Agent 7.65.0

***Added***:

* Add collection of the `certmanager_certificate_renewal_timestamp_seconds` metric as `certificate.renewal_timestamp` ([#19643](https://github.com/DataDog/integrations-core/pull/19643))

## 5.2.0 / 2025-01-16 / Agent 7.63.0

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 5.1.0 / 2024-10-04 / Agent 7.59.0

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 5.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 4.1.2 / 2024-07-05 / Agent 7.55.0

***Fixed***:

* Update config model names ([#17802](https://github.com/DataDog/integrations-core/pull/17802))

## 4.1.1 / 2024-05-31

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 4.1.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 4.0.0 / 2024-01-05 / Agent 7.51.0

***Changed***:

* Add missing config_models files and update the base check version ([#16300](https://github.com/DataDog/integrations-core/pull/16300))

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 3.1.1 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 3.1.0 / 2023-05-26 / Agent 7.46.0

***Added***:

* Add an ignore_connection_errors option to the openmetrics check ([#14504](https://github.com/DataDog/integrations-core/pull/14504))

***Fixed***:

* Update minimum datadog base package version ([#14463](https://github.com/DataDog/integrations-core/pull/14463))
* Deprecate `use_latest_spec` option ([#14446](https://github.com/DataDog/integrations-core/pull/14446))

## 3.0.0 / 2022-09-16 / Agent 7.40.0

***Changed***:

* Migrate to OpenMetrics V2 ([#12344](https://github.com/DataDog/integrations-core/pull/12344))

***Added***:

* Move cert_manager to core ([#12344](https://github.com/DataDog/integrations-core/pull/12344))

## 2.2.0 / 2021-11-03

***Added***:

* Add days to certificate expiration widget to default dashboard ([#1063](https://github.com/DataDog/integrations-extras/pull/1063))

***Fixed***:

* Change cert_manager.clock_time type to gauge ([#1055](https://github.com/DataDog/integrations-extras/pull/1055))

## 2.1.0 / 2021-10-19

***Added***:

* Add 'certmanager_clock_time_seconds' metric collection ([#1031](https://github.com/DataDog/integrations-extras/pull/1031)) Thanks [albertrdixon](https://github.com/albertrdixon).

## 2.0.0 / 2021-03-25

***Added***:

* Overview Dashboard

***Fixed***:

* Fixed ACME related metrics ([#826](https://github.com/DataDog/integrations-extras/pull/826)) This fix breaks backwards compatibility.

## 1.0.0 / 2020-07-27

***Added***:

* First release for cert_manager integration
