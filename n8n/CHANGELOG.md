# CHANGELOG - n8n

<!-- towncrier release notes start -->

## 3.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

***Fixed***:

* Document the `target_info` option in the configuration example. ([#26208](https://github.com/DataDog/integrations-core/pull/26208))

## 2.1.2 / 2026-11-25

***Fixed***:

* Add the `collect_histograms_as_distributions` option to the configuration example and config models. ([#25590](https://github.com/DataDog/integrations-core/pull/25590))

## 2.1.1 / 2026-08-05 / Agent 7.83.0

***Fixed***:

* Require `datadog-checks-base>=37.41.0` since config discovery relies on it. ([#24545](https://github.com/DataDog/integrations-core/pull/24545))

## 2.1.0 / 2026-07-08 / Agent 7.82.0

***Added***:

* Add container-based config discovery support. ([#23964](https://github.com/DataDog/integrations-core/pull/23964))

## 2.0.0 / 2026-05-20 / Agent 7.79.1

***Changed***:

* Improve the n8n metric coverage:

    - Correct missing or incorrect metrics.
    - Add metrics introduced in n8n 2.x (workflow execution duration, audit events, authentication, workflow and user statistics, expression engine, and process memory).
    - Track n8n's dynamic events (workflow cancellations, audit activity, AI nodes, user and credential changes, package and variable changes).
    - Add support for monitoring n8n worker processes alongside the main process. ([#23635](https://github.com/DataDog/integrations-core/pull/23635))

## 1.1.2 / 2026-05-14

***Fixed***:

* Fix default raw metric prefix. ([#23598](https://github.com/DataDog/integrations-core/pull/23598))

## 1.1.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Improve descriptions ([#23047](https://github.com/DataDog/integrations-core/pull/23047))

## 1.1.0 / 2026-04-01 / Agent 7.78.1

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 1.0.0 / 2026-03-18

***Added***:

* Initial Release ([#21835](https://github.com/DataDog/integrations-core/pull/21835))
