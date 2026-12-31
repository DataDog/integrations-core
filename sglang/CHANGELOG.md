# CHANGELOG - SGLang

<!-- towncrier release notes start -->

## 2.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26270](https://github.com/DataDog/integrations-core/pull/26270))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26270](https://github.com/DataDog/integrations-core/pull/26270))

***Fixed***:

* Document the `target_info` option in the configuration example. ([#26208](https://github.com/DataDog/integrations-core/pull/26208))

## 1.1.0 / 2026-11-25

***Added***:

* Collect SGLang host HiCache, cache eviction and reload, sliding-window cache token, and forward occupancy metrics. ([#26040](https://github.com/DataDog/integrations-core/pull/26040))

***Fixed***:

* Add the `collect_histograms_as_distributions` option to the configuration example and config models. ([#25590](https://github.com/DataDog/integrations-core/pull/25590))

## 1.0.0 / 2026-09-30 / Agent 7.85.0

***Added***:

* Add the SGLang integration. ([#25312](https://github.com/DataDog/integrations-core/pull/25312))
