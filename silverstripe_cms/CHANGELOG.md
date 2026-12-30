# CHANGELOG - Silverstripe CMS

<!-- towncrier release notes start -->

## 1.10.0 / 2026-12-22

***Security***:

* Upgrade `pymysql` to 1.2.4 to address upstream security fixes. ([#26335](https://github.com/DataDog/integrations-core/pull/26335))

***Added***:

* Add `SILVERSTRIPE_DATABASE_USE_TLS` and TLS configuration options for MySQL connections while preserving plaintext connections by default. ([#26335](https://github.com/DataDog/integrations-core/pull/26335))

## 1.9.0 / 2026-08-05 / Agent 7.83.0

***Added***:

* Update dependencies ([#24321](https://github.com/DataDog/integrations-core/pull/24321))

## 1.8.0 / 2026-03-18 / Agent 7.78.0

***Added***:

* Update dependencies ([#22707](https://github.com/DataDog/integrations-core/pull/22707))

## 1.7.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 1.6.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 1.5.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 1.4.1 / 2025-09-24 / Agent 7.71.0

***Fixed***:

* Updated to build psycopg from source to fix a problem with FIPS compatibility ([#21074](https://github.com/DataDog/integrations-core/pull/21074))

## 1.4.0 / 2025-09-05

***Added***:

* Update dependencies ([#21217](https://github.com/DataDog/integrations-core/pull/21217))

## 1.3.0 / 2025-09-04 / Agent 7.70.1

***Added***:

* Upgrade to psycopg3 ([#21173](https://github.com/DataDog/integrations-core/pull/21173))

## 1.2.0 / 2025-07-29 / Agent 7.69.0

***Added***:

* Revert upgrade to psycopg3 ([#20881](https://github.com/DataDog/integrations-core/pull/20881))

## 1.1.0 / 2025-07-10

***Added***:

* Upgrade to psycopg3 ([#20601](https://github.com/DataDog/integrations-core/pull/20601))

## 1.0.0 / 2025-03-19 / Agent 7.65.0

***Added***:

* Initial Release ([#19364](https://github.com/DataDog/integrations-core/pull/19364))
