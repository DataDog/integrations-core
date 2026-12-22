# CHANGELOG - php_fpm

<!-- towncrier release notes start -->

## 7.0.0 / 2026-11-25 / Agent 7.87.0

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

## 6.4.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Polish fleet-configurable spec descriptions. ([#22967](https://github.com/DataDog/integrations-core/pull/22967))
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

## 5.1.0 / 2025-01-16 / Agent 7.63.0

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 5.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 4.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 3.3.1 / 2024-05-31 / Agent 7.55.0

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 3.3.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 3.2.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))
* Added support for max_active_processes metric ([#16193](https://github.com/DataDog/integrations-core/pull/16193))

## 3.1.0 / 2023-10-26 / Agent 7.50.0

***Added***:

* Add metric for status page load duration ([#15902](https://github.com/DataDog/integrations-core/pull/15902))

## 3.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 2.2.1 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 2.2.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))

## 2.1.1 / 2022-06-27 / Agent 7.38.0

***Fixed***:

* Fix missing import in PHP-FPM's check ([#12365](https://github.com/DataDog/integrations-core/pull/12365)) Thanks [DennisCGc](https://github.com/DennisCGc).

## 2.1.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Support newer versions of `click` ([#11746](https://github.com/DataDog/integrations-core/pull/11746))
* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 2.0.0 / 2022-02-19 / Agent 7.35.0

***Changed***:

* Add tls_protocols_allowed option documentation ([#11251](https://github.com/DataDog/integrations-core/pull/11251))

***Added***:

* Add `pyproject.toml` file ([#11415](https://github.com/DataDog/integrations-core/pull/11415))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 1.13.1 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Vendor flup client FCGIApp ([#10953](https://github.com/DataDog/integrations-core/pull/10953))
* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 1.13.0 / 2021-11-13 / Agent 7.33.0

***Added***:

* Add runtime configuration validation ([#8969](https://github.com/DataDog/integrations-core/pull/8969))

## 1.12.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))

***Fixed***:

* Bump base package dependency ([#10218](https://github.com/DataDog/integrations-core/pull/10218))
* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 1.11.2 / 2021-08-22 / Agent 7.31.0

***Fixed***:

* Set timeout for socket connection ([#9722](https://github.com/DataDog/integrations-core/pull/9722))

## 1.11.1 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 1.11.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Add config spec ([#7879](https://github.com/DataDog/integrations-core/pull/7879))

***Fixed***:

* Add missing default HTTP headers: Accept, Accept-Encoding ([#7725](https://github.com/DataDog/integrations-core/pull/7725))

## 1.10.1 / 2020-08-10 / Agent 7.22.0

***Fixed***:

* Update ntlm_domain example ([#7118](https://github.com/DataDog/integrations-core/pull/7118))

## 1.10.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Add note about warning concurrency ([#6967](https://github.com/DataDog/integrations-core/pull/6967))

## 1.9.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.8.1 / 2020-04-04 / Agent 7.19.0

***Fixed***:

* Update deprecated imports ([#6088](https://github.com/DataDog/integrations-core/pull/6088))

## 1.8.0 / 2020-01-13 / Agent 7.17.0

***Added***:

* Use lazy logging format ([#5377](https://github.com/DataDog/integrations-core/pull/5377))

## 1.7.0 / 2019-10-11 / Agent 6.15.0

***Added***:

* Add option to override KRB5CCNAME env var ([#4578](https://github.com/DataDog/integrations-core/pull/4578))

## 1.6.0 / 2019-08-24 / Agent 6.14.0

***Added***:

* Add request wrappers to php_fpm ([#4264](https://github.com/DataDog/integrations-core/pull/4264))

## 1.5.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Adhere to code style ([#3555](https://github.com/DataDog/integrations-core/pull/3555))

## 1.4.1 / 2019-03-29 / Agent 6.11.0

***Fixed***:

* Properly ship flup on Python 3 ([#3304](https://github.com/DataDog/integrations-core/pull/3304))

## 1.4.0 / 2018-11-27 / Agent 6.8.0

***Added***:

* Added unix socket support ([#2636][1]) Thanks [pperegrina][2].

## 1.3.1 / 2018-10-12 / Agent 6.6.0

***Fixed***:

* Make the status route-agnostic when using fastcgi ([#2282][3])

## 1.3.0 / 2018-09-04 / Agent 6.5.0

***Added***:

* Support fastcgi requests ([#1997][4])

## 1.2.0 / 2018-07-06 / Agent 6.4.0

***Changed***:

* Add data files to the wheel package ([#1727][6])

***Added***:

* Add exponential backoff when status returns 503 ([#1851][5])

## 1.1.0 / 2018-01-10

***Added***:

* Adds a timeout parameter (#206, thanks @toksvaeth)
* Adds the ability to skip SSL validation (#941, thanks @dntbrme)

## 1.0.0 / 2017-03-22

***Added***:

* adds php_fpm integration.

[1]: https://github.com/DataDog/integrations-core/pull/2636
[2]: https://github.com/pperegrina
[3]: https://github.com/DataDog/integrations-core/pull/2282
[4]: https://github.com/DataDog/integrations-core/pull/1997
[5]: https://github.com/DataDog/integrations-core/pull/1851
[6]: https://github.com/DataDog/integrations-core/pull/1727
