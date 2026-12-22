# CHANGELOG - Dell PowerFlex

<!-- towncrier release notes start -->

## 2.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

***Added***:

* A configured `authorization` header is now replaced by the session token instead of being sent alongside it. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))
* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

## 1.0.1 / 2026-11-25

***Fixed***:

* Use `dell-powerflex` as the log source in the example configuration so logs match the integration log pipeline. ([#25979](https://github.com/DataDog/integrations-core/pull/25979))

## 1.0.0 / 2026-06-09 / Agent 7.81.0

***Added***:

* Initial Release. ([#23183](https://github.com/DataDog/integrations-core/pull/23183))
