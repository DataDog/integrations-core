# CHANGELOG - paloaltonetworks

<!-- towncrier release notes start -->

## 5.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26269](https://github.com/DataDog/integrations-core/pull/26269))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26269](https://github.com/DataDog/integrations-core/pull/26269))

## 4.1.0 / 2026-11-25

***Added***:

* Add a direction-free `power.alarm` metric. ([#26134](https://github.com/DataDog/integrations-core/pull/26134))

***Fixed***:

* Stop sending `license.days_left` for expired licenses. ([#26129](https://github.com/DataDog/integrations-core/pull/26129))

## 4.0.0 / 2026-11-04 / Agent 7.86.0

***Removed***:

* Remove the threat log count metric and the `collect_threats` option. Threat logs are still collected by the log integration. ([#25866](https://github.com/DataDog/integrations-core/pull/25866))

## 3.5.0 / 2026-11-02

***Added***:

* Collect HA link counters, BGP and OSPF metrics on firewalls running the Advanced Routing Engine, and the `bgp.peer.prefixes.incoming.accepted` metric. ([#25806](https://github.com/DataDog/integrations-core/pull/25806))

## 3.4.0 / 2026-10-29

***Added***:

* Add metrics and Network Device Monitoring metadata collection from the PAN-OS XML API. ([#25662](https://github.com/DataDog/integrations-core/pull/25662))

## 3.3.0 / 2026-03-18 / Agent 7.78.0

***Added***:

* Add ndm_syslog:true tag to log configuration to enable NDM device syslog correlation. ([#22674](https://github.com/DataDog/integrations-core/pull/22674))

## 3.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 3.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 3.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

## 2.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 1.2.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump Python version from py3.9 to py3.11 ([#16302](https://github.com/DataDog/integrations-core/pull/16302))

## 1.1.1 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 1.1.0 / 2022-02-19 / Agent 7.35.0

***Added***:

* Add `pyproject.toml` file ([#11411](https://github.com/DataDog/integrations-core/pull/11411))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 1.0.1 / 2021-10-04 / Agent 7.32.0

***Fixed***:

* Fix packaging ([#10146](https://github.com/DataDog/integrations-core/pull/10146))

## 1.0.0 / 2021-09-16

***Added***:

* Added palo alto networks firewall integration ([#8637](https://github.com/DataDog/integrations-core/pull/8637))
