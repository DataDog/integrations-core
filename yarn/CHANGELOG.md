# CHANGELOG - yarn

<!-- towncrier release notes start -->

## 9.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

***Added***:

* Service check messages now say `Request failed` for a URL with a missing or unsupported scheme, and `Request timeout` for a read timeout while receiving the response body. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))
* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

## 8.4.2 / 2026-07-08 / Agent 7.82.0

***Fixed***:

* Reformat auto-generated `config_models` files following the migration of the model formatter from black to ruff. No behavior or type-contract change. ([#23588](https://github.com/DataDog/integrations-core/pull/23588))

## 8.4.1 / 2026-04-15 / Agent 7.79.0

***Fixed***:

* Polish fleet-configurable spec descriptions. ([#22967](https://github.com/DataDog/integrations-core/pull/22967))

## 8.4.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 8.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

***Fixed***:

* Update conf.yaml to display 'default' field defined in spec.yaml ([#21744](https://github.com/DataDog/integrations-core/pull/21744))

## 8.2.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 8.1.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))

## 8.1.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 8.0.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 8.0.0 / 2025-07-10 / Agent 7.69.0

***Changed***:

* Bump datadog_checks_base to 37.16.0 ([#20711](https://github.com/DataDog/integrations-core/pull/20711))

## 7.1.0 / 2025-01-16 / Agent 7.63.0

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 7.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 6.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 5.3.1 / 2024-05-31 / Agent 7.55.0

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 5.3.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 5.2.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 5.1.0 / 2023-11-10 / Agent 7.50.0

***Added***:

* Add `yarn.metrics.decommissioning_nodes` metric ([#15980](https://github.com/DataDog/integrations-core/pull/15980))

## 5.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 4.3.2 / 2023-07-13 / Agent 7.47.0

***Fixed***:

* Bump the minimum datadog-checks-base version ([#15217](https://github.com/DataDog/integrations-core/pull/15217))

## 4.3.1 / 2023-07-10

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 4.3.0 / 2023-01-20 / Agent 7.43.0

***Added***:

* Collect metrics from all application states ([#13697](https://github.com/DataDog/integrations-core/pull/13697))

## 4.2.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))

## 4.1.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

***Fixed***:

* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 4.0.0 / 2022-02-19 / Agent 7.35.0

***Changed***:

* Add tls_protocols_allowed option documentation ([#11251](https://github.com/DataDog/integrations-core/pull/11251))

***Added***:

* Add `pyproject.toml` file ([#11462](https://github.com/DataDog/integrations-core/pull/11462))
* Add sublevel queue scheduler metrics to Yarn ([#11228](https://github.com/DataDog/integrations-core/pull/11228))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 3.0.0 / 2022-02-03

***Changed***:

* Collect value-only application tags ([#11219](https://github.com/DataDog/integrations-core/pull/11219))

## 2.1.1 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 2.1.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))
* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

***Fixed***:

* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 2.0.0 / 2021-08-22 / Agent 7.31.0

***Changed***:

* Remove messages for integrations for OK service checks ([#9888](https://github.com/DataDog/integrations-core/pull/9888))

***Added***:

* Use `display_default` as a fallback for `default` when validating config models ([#9739](https://github.com/DataDog/integrations-core/pull/9739))

## 1.19.1 / 2021-06-07 / Agent 7.29.0

***Fixed***:

* Remove required when there are default values ([#9475](https://github.com/DataDog/integrations-core/pull/9475))

## 1.19.0 / 2021-05-28

***Added***:

* Add runtime configuration validation ([#9009](https://github.com/DataDog/integrations-core/pull/9009))

## 1.18.0 / 2021-03-07 / Agent 7.27.0

***Added***:

* Rename cluster_name tag to yarn_cluster ([#8579](https://github.com/DataDog/integrations-core/pull/8579))
* Yarn config option to disable node metrics collection ([#8591](https://github.com/DataDog/integrations-core/pull/8591))

## 1.17.1 / 2021-02-09

***Fixed***:

* Avoid failing on KeyError ([#8563](https://github.com/DataDog/integrations-core/pull/8563))
* Bump minimum package ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 1.17.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Add ability to dynamically get authentication information ([#7660](https://github.com/DataDog/integrations-core/pull/7660))
* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

## 1.16.0 / 2020-09-21 / Agent 7.23.0

***Added***:

* Add RequestsWrapper option to support UTF-8 for basic auth ([#7441](https://github.com/DataDog/integrations-core/pull/7441))

***Fixed***:

* Update proxy section in conf.yaml ([#7336](https://github.com/DataDog/integrations-core/pull/7336))

## 1.15.0 / 2020-08-10 / Agent 7.22.0

***Added***:

* Add config specs for YARN integration ([#7167](https://github.com/DataDog/integrations-core/pull/7167))
* Add ability to split YARN application tags into Datadog tags ([#7101](https://github.com/DataDog/integrations-core/pull/7101)) Thanks [nicodv](https://github.com/nicodv).

***Fixed***:

* Update logs config service field to optional ([#7209](https://github.com/DataDog/integrations-core/pull/7209))

## 1.14.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Add note about warning concurrency ([#6967](https://github.com/DataDog/integrations-core/pull/6967))

## 1.13.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.12.1 / 2020-04-04 / Agent 7.19.0

***Fixed***:

* Update deprecated imports ([#6088](https://github.com/DataDog/integrations-core/pull/6088))

## 1.12.0 / 2020-01-13 / Agent 7.17.0

***Added***:

* Use lazy logging format ([#5398](https://github.com/DataDog/integrations-core/pull/5398))
* Use lazy logging format ([#5377](https://github.com/DataDog/integrations-core/pull/5377))

***Fixed***:

* Add additional mapping tests ([#5146](https://github.com/DataDog/integrations-core/pull/5146))

## 1.11.0 / 2019-12-02 / Agent 7.16.0

***Added***:

* Add version metadata ([#4986](https://github.com/DataDog/integrations-core/pull/4986))
* Add yarn application status mapping ([#4642](https://github.com/DataDog/integrations-core/pull/4642))

## 1.10.0 / 2019-10-11 / Agent 6.15.0

***Added***:

* Add option to override KRB5CCNAME env var ([#4578](https://github.com/DataDog/integrations-core/pull/4578))

## 1.9.0 / 2019-07-09 / Agent 6.13.0

***Added***:

* Use the new RequestsWrapper for connecting to services ([#4059](https://github.com/DataDog/integrations-core/pull/4059))

## 1.8.0 / 2019-06-19

***Deprecated***:

* Add yarn.apps.<METRIC>_gauge metrics and deprecate yarn.apps.<METRIC> metrics ([#3927](https://github.com/DataDog/integrations-core/pull/3927))

## 1.7.1 / 2019-06-13 / Agent 6.12.0

***Fixed***:

* Fix `application_tags` in conf file ([#3908](https://github.com/DataDog/integrations-core/pull/3908))

## 1.7.0 / 2019-05-14

***Added***:

* Adhere to code style ([#3585](https://github.com/DataDog/integrations-core/pull/3585))

## 1.6.0 / 2019-02-18 / Agent 6.10.0

***Added***:

* Support Kerberos auth ([#2824](https://github.com/DataDog/integrations-core/pull/2824))

## 1.5.0 / 2019-01-04 / Agent 6.9.0

***Added***:

* Support Python 3 ([#2786](https://github.com/DataDog/integrations-core/pull/2786))

## 1.4.0 / 2018-09-04 / Agent 6.5.0

***Added***:

* Add option to verify ssl certificate ([#1739](https://github.com/DataDog/integrations-core/pull/1739))

***Fixed***:

* Fix bug and typo in DEFAULT_CLUSTER_NAME for YARN check ([#1814](https://github.com/DataDog/integrations-core/pull/1814)) Thanks [eplanet](https://github.com/eplanet).
* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 1.3.0 / 2018-06-13

***Added***:

* Add support for HTTP authentication ([#1684](https://github.com/DataDog/integrations-core/pull/1684))

## 1.2.0 / 2018-05-11

***Added***:

* adds custom tag support for service checks.

## 1.1.0 / 2017-07-18

***Added***:

* adds configuration option to choose whether to collect yarn.app.* metrics ([#505](https://github)com/DataDog/integrations-core/issues/505)
* adds yarn capacityScheduler integration ([#286](https://github.com/DataDog/integrations-core/issues/286), thanks [@alanbover](https://github)com/alanbover)

## 1.0.0 / 2017-03-22

***Added***:

* adds yarn integration.
