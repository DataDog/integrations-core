# CHANGELOG - nginx

<!-- towncrier release notes start -->

## 11.0.0 / 2026-11-25 / Agent 7.87.0

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

## 10.0.0 / 2026-08-07 / Agent 7.83.0

***Changed***:

* Bump minimum datadog_checks_base to latest release. ([#24801](https://github.com/DataDog/integrations-core/pull/24801))

## 9.5.0 / 2026-08-05

***Added***:

* Add container-based config discovery support. ([#24118](https://github.com/DataDog/integrations-core/pull/24118))

## 9.4.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Polish fleet-configurable spec descriptions. ([#22967](https://github.com/DataDog/integrations-core/pull/22967))

## 9.4.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 9.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 9.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

***Fixed***:

* Touch up on the nginx config template ([#21757](https://github.com/DataDog/integrations-core/pull/21757))

## 9.1.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))

## 9.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 9.0.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 9.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

## 8.1.0 / 2025-01-16 / Agent 7.63.0

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 8.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 7.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 6.3.1 / 2024-05-31 / Agent 7.55.0

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 6.3.0 / 2024-03-22 / Agent 7.53.0

***Added***:

* Tag metrics with Nginx host and port. ([#17233](https://github.com/DataDog/integrations-core/pull/17233))

***Fixed***:

* Document that disabling generic tags only matters for service checks ([#17173](https://github.com/DataDog/integrations-core/pull/17173))

## 6.2.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Suppport the upstream response time if use_vts is true ([#16720](https://github.com/DataDog/integrations-core/pull/16720))
* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

***Fixed***:

* Fix typo ([#16717](https://github.com/DataDog/integrations-core/pull/16717))

## 6.1.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 6.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 5.4.2 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 5.4.1 / 2023-04-14 / Agent 7.45.0

***Fixed***:

* Fix a typo in the `disable_generic_tags` option description ([#14246](https://github.com/DataDog/integrations-core/pull/14246))

## 5.4.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))

## 5.3.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 5.2.1 / 2022-02-24 / Agent 7.35.0

***Fixed***:

* Adjust endpoint detection logic for warn log ([#11567](https://github.com/DataDog/integrations-core/pull/11567))

## 5.2.0 / 2022-02-19

***Added***:

* Add `pyproject.toml` file ([#11404](https://github.com/DataDog/integrations-core/pull/11404))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 5.1.0 / 2022-02-03

***Added***:

* Allow for percentile aggregations for NGINX integration response time metrics ([#11252](https://github.com/DataDog/integrations-core/pull/11252))

***Fixed***:

* Instruct the user to fix the error ([#11107](https://github.com/DataDog/integrations-core/pull/11107))

## 5.0.0 / 2022-01-08 / Agent 7.34.0

***Changed***:

* Add `server` default group for all monitor special cases ([#10976](https://github.com/DataDog/integrations-core/pull/10976))

***Added***:

* Add option to dynamically determine what APIs to query for metrics ([#10815](https://github.com/DataDog/integrations-core/pull/10815))

***Fixed***:

* Bump base package ([#11061](https://github.com/DataDog/integrations-core/pull/11061))
* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))
* Bump base package dependency ([#10930](https://github.com/DataDog/integrations-core/pull/10930))

## 4.1.0 / 2021-12-08

***Added***:

* Add support for NGINX Plus versions 4-7 ([#10750](https://github.com/DataDog/integrations-core/pull/10750))

## 4.0.0 / 2021-10-04 / Agent 7.32.0

***Changed***:

* Add disable generic tags option ([#10249](https://github.com/DataDog/integrations-core/pull/10249))

***Added***:

* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))
* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

***Fixed***:

* Bump base package dependency ([#10218](https://github.com/DataDog/integrations-core/pull/10218))
* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 3.13.0 / 2021-08-22 / Agent 7.31.0

***Added***:

* Use `display_default` as a fallback for `default` when validating config models ([#9739](https://github.com/DataDog/integrations-core/pull/9739))

## 3.12.0 / 2021-04-19 / Agent 7.28.0

***Added***:

* Add runtime configuration validation ([#8962](https://github.com/DataDog/integrations-core/pull/8962))

## 3.11.2 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Rename config spec example consumer option `default` to `display_default` ([#8593](https://github.com/DataDog/integrations-core/pull/8593))
* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 3.11.1 / 2021-01-26 / Agent 7.26.0

***Fixed***:

* Lower log level for version metadata submission ([#8448](https://github.com/DataDog/integrations-core/pull/8448))

## 3.11.0 / 2021-01-25

***Added***:

* Add support for nginx API v3 ([#8392](https://github.com/DataDog/integrations-core/pull/8392))

## 3.10.1 / 2020-11-16 / Agent 7.25.0

***Fixed***:

* Fix version metadata collection ([#7972](https://github.com/DataDog/integrations-core/pull/7972))

## 3.10.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Add ability to dynamically get authentication information ([#7660](https://github.com/DataDog/integrations-core/pull/7660))
* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

## 3.9.0 / 2020-09-21 / Agent 7.23.0

***Added***:

* Add RequestsWrapper option to support UTF-8 for basic auth ([#7441](https://github.com/DataDog/integrations-core/pull/7441))
* Option to disable stream api checking in Nginx Plus ([#7241](https://github.com/DataDog/integrations-core/pull/7241)) Thanks [szibis](https://github.com/szibis).

***Fixed***:

* Update proxy section in conf.yaml ([#7336](https://github.com/DataDog/integrations-core/pull/7336))

## 3.8.1 / 2020-08-10 / Agent 7.22.0

***Fixed***:

* Update logs config service field to optional ([#7209](https://github.com/DataDog/integrations-core/pull/7209))
* DOCS-838 Template wording ([#7038](https://github.com/DataDog/integrations-core/pull/7038))
* Update ntlm_domain example ([#7118](https://github.com/DataDog/integrations-core/pull/7118))

## 3.8.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Add note about warning concurrency ([#6967](https://github.com/DataDog/integrations-core/pull/6967))
* Add config specs ([#6797](https://github.com/DataDog/integrations-core/pull/6797))

***Fixed***:

* Fix template specs typos ([#6912](https://github.com/DataDog/integrations-core/pull/6912))

## 3.7.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 3.6.1 / 2020-04-04 / Agent 7.19.0

***Fixed***:

* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))

## 3.6.0 / 2020-01-13 / Agent 7.17.0

***Added***:

* Use lazy logging format ([#5398](https://github.com/DataDog/integrations-core/pull/5398))
* Use lazy logging format ([#5377](https://github.com/DataDog/integrations-core/pull/5377))

***Fixed***:

* Handle missing version ([#5250](https://github.com/DataDog/integrations-core/pull/5250))

## 3.5.0 / 2019-12-02 / Agent 7.16.0

***Added***:

* Submit version metadata ([#4736](https://github.com/DataDog/integrations-core/pull/4736))

## 3.4.0 / 2019-10-11 / Agent 6.15.0

***Added***:

* Add option to override KRB5CCNAME env var ([#4578](https://github.com/DataDog/integrations-core/pull/4578))

## 3.3.0 / 2019-08-24 / Agent 6.14.0

***Added***:

* Add requests wrapper to Nginx ([#4268](https://github.com/DataDog/integrations-core/pull/4268))

## 3.2.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Simplify JSON flattening for timestamps and bool ([#3648](https://github.com/DataDog/integrations-core/pull/3648)) Thanks [jd](https://github.com/jd).
* Adhere to code style ([#3545](https://github.com/DataDog/integrations-core/pull/3545))

## 3.1.0 / 2019-01-04 / Agent 6.9.0

***Added***:

* Support Python 3 ([#2716](https://github.com/DataDog/integrations-core/pull/2716))

## 3.0.0 / 2018-09-04 / Agent 6.5.0

***Changed***:

* Send correct count values for NGINX ever increasing counters ([#2041](https://github.com/DataDog/integrations-core/pull/2041))

***Fixed***:

* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 2.2.0 / 2018-06-04

***Changed***:

* Log warning, not exception, when trying to collect stream metrics ([#1536](https://github.com/DataDog/integrations-core/pull/1536))

***Added***:

* Add support for VTS module ([#1295](https://github.com/DataDog/integrations-core/pull/1295)) Thanks [mattjbray](https://github.com/mattjbray)

## 2.1.0 / 2018-05-11

***Added***:

* Add custom tag support to service checks.

## 2.0.0 / 2018-03-23

***Added***:

* Better process status output for good metric names. Breaking if using the badly named metrics in app ([#1053](https://github)com/DataDog/integrations-core/issues/1053)

## 1.2.0 / 2018-02-13

***Added***:

* Make the check compatible with the new Plus API. [#1013](https://github.com/DataDog/integrations-core/issues/1013)
* Adding configuration for log collection in `conf.yaml`
* allows the bypassing of proxy settings ([#1051](https://github.com/DataDog/integrations-core/pull/1051))

## 1.1.0 / 2017-07-18

***Fixed***:

* adds duplicate nginx.upstream.peers.response.*xx_count metrics with type count. [#559](https://github.com/DataDog/integrations-core/issues/559)

## 1.0.0 / 2017-03-22

***Added***:

* adds nginx integration.
