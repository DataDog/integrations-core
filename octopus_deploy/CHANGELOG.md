# CHANGELOG - Octopus Deploy

<!-- towncrier release notes start -->

## 3.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

***Added***:

* An `octopus_endpoint` without a URL scheme now reports the API as unreachable instead of failing the check run. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))
* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

## 2.4.1 / 2026-10-29 / Agent 7.86.0

***Fixed***:

* Reduce API calls per check run: list tasks once per space instead of twice per project, list projects once per space instead of once per project group, fetch deployments in bulk by id, and raise the default `paginated_limit` from 30 to 300. ([#25342](https://github.com/DataDog/integrations-core/pull/25342))

## 2.4.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 2.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

***Fixed***:

* Update conf.yaml to display 'default' field defined in spec.yaml ([#21744](https://github.com/DataDog/integrations-core/pull/21744))

## 2.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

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

## 1.0.2 / 2025-03-19 / Agent 7.65.0

***Fixed***:

* Update logs configuration example. ([#19543](https://github.com/DataDog/integrations-core/pull/19543))

## 1.0.1 / 2025-02-20 / Agent 7.64.0

***Fixed***:

* Add `role_name` tag key to machine metrics. ([#19613](https://github.com/DataDog/integrations-core/pull/19613))
* Add validation that filtering is in place. ([#19631](https://github.com/DataDog/integrations-core/pull/19631))

## 1.0.0 / 2025-01-24 / Agent 7.63.0

***Added***:

* Initial Release ([#18488](https://github.com/DataDog/integrations-core/pull/18488))

***Fixed***:

* Add `tls_ciphers` param to integration ([#19432](https://github.com/DataDog/integrations-core/pull/19432))
