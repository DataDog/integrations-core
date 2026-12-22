# CHANGELOG - Hazelcast

<!-- towncrier release notes start -->

## 7.0.0 / 2026-11-25 / Agent 7.87.0

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26128](https://github.com/DataDog/integrations-core/pull/26128))

## 6.7.0 / 2026-08-05 / Agent 7.83.0

***Added***:

* Update dependencies ([#24321](https://github.com/DataDog/integrations-core/pull/24321))

## 6.6.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 6.5.0 / 2026-03-18

***Added***:

* Update dependencies ([#22707](https://github.com/DataDog/integrations-core/pull/22707))

## 6.4.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 6.3.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Add allowed values list on kerberos_auth field ([#20879](https://github.com/DataDog/integrations-core/pull/20879))

## 6.3.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 6.2.1 / 2025-08-07 / Agent 7.70.0

***Fixed***:

* Improve descriptions and examples in example configuration file ([#20878](https://github.com/DataDog/integrations-core/pull/20878))

## 6.2.0 / 2025-01-25 / Agent 7.63.0

***Added***:

* Update dependencies ([#19430](https://github.com/DataDog/integrations-core/pull/19430))

## 6.1.0 / 2025-01-16

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 6.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 5.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 4.1.0 / 2024-09-06

***Added***:

* Bump hazalcast-python-client version for Python 3.12 support ([#18520](https://github.com/DataDog/integrations-core/pull/18520))

## 4.0.0 / 2024-09-05

***Changed***:

* Drop name from excluded tags.
  Updated Hazelcast and Management Center to use version 5.x.
  Updated the status to reflect health of Management Center (Not Hazelcast cluster state). ([#17367](https://github.com/DataDog/integrations-core/pull/17367))

***Added***:

* Added metrics for queues, topics and reliable topics. ([#17367](https://github.com/DataDog/integrations-core/pull/17367))

## 3.2.1 / 2024-05-31 / Agent 7.55.0

***Fixed***:

* Update the description for the `tls_ca_cert` config option to use `openssl rehash` instead of `c_rehash` ([#16981](https://github.com/DataDog/integrations-core/pull/16981))

## 3.2.0 / 2024-02-16 / Agent 7.52.0

***Added***:

* Update the configuration file to include the new oauth options parameter ([#16835](https://github.com/DataDog/integrations-core/pull/16835))

## 3.1.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 3.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 2.1.1 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 2.1.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Update HTTP config spec templates ([#12890](https://github.com/DataDog/integrations-core/pull/12890))

## 2.0.1 / 2022-04-05 / Agent 7.36.0

***Fixed***:

* Remove check options from jmx template ([#11686](https://github.com/DataDog/integrations-core/pull/11686))
* Remove outdated warning in the description for the `tls_ignore_warning` option ([#11591](https://github.com/DataDog/integrations-core/pull/11591))

## 2.0.0 / 2022-02-19 / Agent 7.35.0

***Changed***:

* Add tls_protocols_allowed option documentation ([#11251](https://github.com/DataDog/integrations-core/pull/11251))

***Added***:

* Add `pyproject.toml` file ([#11360](https://github.com/DataDog/integrations-core/pull/11360))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 1.6.1 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Bump base check dependency ([#10926](https://github.com/DataDog/integrations-core/pull/10926))
* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 1.6.0 / 2021-11-13 / Agent 7.33.0

***Added***:

* Add runtime configuration validation ([#8926](https://github.com/DataDog/integrations-core/pull/8926))

***Fixed***:

* Fix description of JMX options ([#10454](https://github.com/DataDog/integrations-core/pull/10454))

## 1.5.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Add HTTP option to control the size of streaming responses ([#10183](https://github.com/DataDog/integrations-core/pull/10183))
* Add allow_redirect option ([#10160](https://github.com/DataDog/integrations-core/pull/10160))

***Fixed***:

* Fix the description of the `allow_redirects` HTTP option ([#10195](https://github.com/DataDog/integrations-core/pull/10195))

## 1.4.0 / 2021-07-12 / Agent 7.30.0

***Added***:

* Enable `new_gc_metrics` JMX config option for new installations ([#9501](https://github.com/DataDog/integrations-core/pull/9501))

## 1.3.2 / 2021-05-28 / Agent 7.29.0

***Fixed***:

* Fix defaults for `collect_default_metrics` JMX config option ([#9441](https://github.com/DataDog/integrations-core/pull/9441))
* Fix JMX config spec ([#9364](https://github.com/DataDog/integrations-core/pull/9364))

## 1.3.1 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 1.3.0 / 2020-12-11 / Agent 7.25.0

***Added***:

* Document new collect_default_jvm_metrics flag for JMXFetch integrations ([#8153](https://github.com/DataDog/integrations-core/pull/8153))

## 1.2.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

## 1.1.4 / 2020-09-21 / Agent 7.23.0

***Fixed***:

* Use consistent formatting for boolean values ([#7405](https://github.com/DataDog/integrations-core/pull/7405))

## 1.1.3 / 2020-08-10 / Agent 7.22.0

***Fixed***:

* Update logs config service field to optional ([#7209](https://github.com/DataDog/integrations-core/pull/7209))
* Add new_gc_metrics to all jmx integrations ([#7073](https://github.com/DataDog/integrations-core/pull/7073))

## 1.1.2 / 2020-06-29 / Agent 7.21.0

***Fixed***:

* Assert new jvm metrics ([#6996](https://github.com/DataDog/integrations-core/pull/6996))
* Fix template specs typos ([#6912](https://github.com/DataDog/integrations-core/pull/6912))
* Adjust jmxfetch config ([#6864](https://github.com/DataDog/integrations-core/pull/6864))

## 1.1.1 / 2020-05-21 / Agent 7.20.0

***Fixed***:

* Document `mc_cluster_states` configuration option ([#6704](https://github.com/DataDog/integrations-core/pull/6704))

## 1.1.0 / 2020-05-17

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.0.0 / 2020-04-23

***Added***:

* Add Hazelcast integration ([#6236](https://github.com/DataDog/integrations-core/pull/6236))
