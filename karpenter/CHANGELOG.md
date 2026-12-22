# CHANGELOG - karpenter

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

## 3.5.0 / 2026-10-01 / Agent 7.85.0

***Added***:

* Add Autodiscovery support via `ad_identifiers`. ([#25310](https://github.com/DataDog/integrations-core/pull/25310))

## 3.4.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Use `8080` as the default metrics port and fix docs references ([#22860](https://github.com/DataDog/integrations-core/pull/22860))
* Improve descriptions ([#23047](https://github.com/DataDog/integrations-core/pull/23047))

## 3.4.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 3.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 3.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Add support for Karpenter v1.8 metrics ([#21819](https://github.com/DataDog/integrations-core/pull/21819))
* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 3.1.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))

## 3.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 3.0.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 3.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

## 2.3.0 / 2025-05-15 / Agent 7.67.0

***Added***:

* Add Karpenter v1.4 metrics ([#20110](https://github.com/DataDog/integrations-core/pull/20110))

## 2.2.0 / 2025-01-16 / Agent 7.63.0

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 2.1.0 / 2024-10-04 / Agent 7.59.0

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 2.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 1.6.0 / 2024-09-23

***Added***:

* Update Karpenter Metrics for Karpenter V1 ([#18448](https://github.com/DataDog/integrations-core/pull/18448))

## 1.5.0 / 2024-08-09 / Agent 7.57.0

***Added***:

* Add new offering_price_estimate metric. Changed in Karpenter version 0.36.0 ([#18248](https://github.com/DataDog/integrations-core/pull/18248))

## 1.4.1 / 2024-07-05 / Agent 7.55.0

***Fixed***:

* Update config model names ([#17802](https://github.com/DataDog/integrations-core/pull/17802))

## 1.4.0 / 2024-05-31

***Added***:

* Add new metrics ([#17661](https://github.com/DataDog/integrations-core/pull/17661))

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 1.3.0 / 2024-03-22 / Agent 7.53.0

***Added***:

* New karpenter metrics. ([#17127](https://github.com/DataDog/integrations-core/pull/17127))

## 1.2.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 1.1.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 1.0.0 / 2023-11-10 / Agent 7.50.0

***Added***:

* Initial release. ([#16082](https://github.com/DataDog/integrations-core/pull/16082))
