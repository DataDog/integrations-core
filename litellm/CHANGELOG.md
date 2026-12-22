# CHANGELOG - LiteLLM

<!-- towncrier release notes start -->

## 3.0.1 / 2026-12-22

***Fixed***:

* Document the `target_info` option in the configuration example. ([#26208](https://github.com/DataDog/integrations-core/pull/26208))

## 3.0.0 / 2026-11-25

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Fixed***:

* Add the `collect_histograms_as_distributions` option to the configuration example and config models. ([#25590](https://github.com/DataDog/integrations-core/pull/25590))

## 2.6.0 / 2026-09-10 / Agent 7.84.0

***Added***:

* Add new metrics introduced up to LiteLLM version 1.95.0. ([#24955](https://github.com/DataDog/integrations-core/pull/24955))

## 2.5.0 / 2026-06-09 / Agent 7.81.0

***Added***:

* add support for new metric names litellm_remaining_tokens_metric and litellm_remaining_requests_metric ([#23957](https://github.com/DataDog/integrations-core/pull/23957))

## 2.4.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Improve descriptions ([#23047](https://github.com/DataDog/integrations-core/pull/23047))

## 2.4.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 2.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 2.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

***Fixed***:

* Add a renamed metric that was missed from the [1.75 release of LiteLLM](https://github.com/BerriAI/litellm/pull/13271) ([#21877](https://github.com/DataDog/integrations-core/pull/21877))

## 2.1.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))

## 2.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 2.0.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 2.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

***Added***:

* Add endpoint health metrics ([#20622](https://github.com/DataDog/integrations-core/pull/20622))

## 1.0.0 / 2025-06-12 / Agent 7.68.0

***Added***:

* Initial Release ([#20480](https://github.com/DataDog/integrations-core/pull/20480))
