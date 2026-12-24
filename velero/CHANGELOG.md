# CHANGELOG - Velero

<!-- towncrier release notes start -->

## 4.0.1 / 2026-12-22

***Fixed***:

* Document the `target_info` option in the configuration example. ([#26208](https://github.com/DataDog/integrations-core/pull/26208))

## 4.0.0 / 2026-11-25

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26073](https://github.com/DataDog/integrations-core/pull/26073))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26073](https://github.com/DataDog/integrations-core/pull/26073))

***Fixed***:

* Add the `collect_histograms_as_distributions` option to the configuration example and config models. ([#25590](https://github.com/DataDog/integrations-core/pull/25590))

## 3.5.0 / 2026-10-01 / Agent 7.85.0

***Added***:

* Add container-based config discovery support. ([#24507](https://github.com/DataDog/integrations-core/pull/24507))

## 3.4.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Improve descriptions ([#23047](https://github.com/DataDog/integrations-core/pull/23047))

## 3.4.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 3.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 3.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 3.1.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))

## 3.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 3.0.2 / 2025-09-17 / Agent 7.71.0

***Fixed***:

* Remove usage of bitnami images for testing and add ruff rules from parent directory ([#21274](https://github.com/DataDog/integrations-core/pull/21274))

## 3.0.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 3.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

## 2.0.0 / 2025-03-21 / Agent 7.65.0

***Changed***:

* Rename `velero.backup` and `velero.restore` metrics ([#19904](https://github.com/DataDog/integrations-core/pull/19904))

## 1.0.0 / 2025-03-19

***Added***:

* Initial Release ([#19539](https://github.com/DataDog/integrations-core/pull/19539))
