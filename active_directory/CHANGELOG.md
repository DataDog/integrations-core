# CHANGELOG - active_directory

<!-- towncrier release notes start -->

## 5.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 37.40.0. ([#26109](https://github.com/DataDog/integrations-core/pull/26109))

***Added***:

* Add an opt-in `collect_directory` mode that sends Active Directory users and computers to Datadog as generic resources. ([#26109](https://github.com/DataDog/integrations-core/pull/26109))
* Add `domain_sid` to `active_directory_user` and `active_directory_computer` records. ([#26465](https://github.com/DataDog/integrations-core/pull/26465))

***Fixed***:

* Read Active Directory privileged group membership from `memberOf` instead of a search per group, falling back to that search when an ACL hides the DN of a nested group, skip records whose DN the Agent cannot read instead of failing the crawl, and warn when a crawl sends more records than `genresources.input_chan_size`. ([#26334](https://github.com/DataDog/integrations-core/pull/26334))

## 4.8.0 / 2026-08-05 / Agent 7.83.0

***Added***:

* Update dependencies ([#24321](https://github.com/DataDog/integrations-core/pull/24321))

## 4.7.0 / 2026-05-14 / Agent 7.80.0

***Added***:

* Expose the `include_total` option in the perf-counter spec, allowing the `_Total` aggregate instance to be collected for selected performance objects. ([#23530](https://github.com/DataDog/integrations-core/pull/23530))

## 4.6.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

## 4.5.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 4.4.1 / 2025-10-10 / Agent 7.72.0

***Fixed***:

* Fix AD metric types and metadata.csv ([#21610](https://github.com/DataDog/integrations-core/pull/21610))

## 4.4.0 / 2025-10-02

***Added***:

* Add Netlogon, Security, DHCP Server, DFSR metrics and expand NTDS metrics. ([#20894](https://github.com/DataDog/integrations-core/pull/20894))
* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 4.3.0 / 2025-09-05 / Agent 7.71.0

***Added***:

* Update dependencies ([#21217](https://github.com/DataDog/integrations-core/pull/21217))

## 4.2.0 / 2025-04-09 / Agent 7.66.0

***Added***:

* Update dependencies ([#19962](https://github.com/DataDog/integrations-core/pull/19962))

## 4.1.0 / 2025-01-25 / Agent 7.63.0

***Added***:

* Update dependencies ([#19430](https://github.com/DataDog/integrations-core/pull/19430))

## 4.0.0 / 2024-10-04 / Agent 7.59.0

***Removed***:

* Remove support for Python 2. ([#18580](https://github.com/DataDog/integrations-core/pull/18580))

***Fixed***:

* Bump the version of datadog-checks-base to 37.0.0 ([#18617](https://github.com/DataDog/integrations-core/pull/18617))

## 3.0.0 / 2024-10-01 / Agent 7.58.0

***Changed***:

* Bump minimum version of base check ([#18733](https://github.com/DataDog/integrations-core/pull/18733))

***Added***:

* Bump the python version from 3.11 to 3.12 ([#18212](https://github.com/DataDog/integrations-core/pull/18212))

## 2.1.1 / 2024-07-05 / Agent 7.55.0

***Fixed***:

* Update config model names ([#17802](https://github.com/DataDog/integrations-core/pull/17802))

## 2.1.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

***Fixed***:

* Update the default path to the log file in the configuration ([#15485](https://github.com/DataDog/integrations-core/pull/15485))

## 2.0.0 / 2023-08-10 / Agent 7.48.0

***Changed***:

* Bump the minimum base check version ([#15448](https://github.com/DataDog/integrations-core/pull/15448))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 1.17.1 / 2023-07-13 / Agent 7.47.0

***Fixed***:

* Bump the minimum datadog-checks-base version ([#15217](https://github.com/DataDog/integrations-core/pull/15217))

## 1.17.0 / 2023-07-10

***Added***:

* Bump dependencies for Agent 7.47 ([#15145](https://github.com/DataDog/integrations-core/pull/15145))
* Upgrade Pydantic model code generator ([#14779](https://github.com/DataDog/integrations-core/pull/14779))

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 1.16.0 / 2022-07-18 / Agent 7.39.0

***Added***:

* Add functionality to load the legacy version of the integration ([#12396](https://github.com/DataDog/integrations-core/pull/12396))

## 1.15.1 / 2022-05-15 / Agent 7.37.0

***Fixed***:

* Upgrade dependencies ([#11958](https://github.com/DataDog/integrations-core/pull/11958))

## 1.15.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Upgrade dependencies ([#11726](https://github.com/DataDog/integrations-core/pull/11726))
* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

## 1.14.0 / 2022-02-23 / Agent 7.35.0

***Added***:

* Add `pyproject.toml` file ([#11551](https://github.com/DataDog/integrations-core/pull/11551))

## 1.13.0 / 2022-01-08 / Agent 7.34.0

***Added***:

* Support new implementation of Windows performance counters on Python 3 ([#10850](https://github.com/DataDog/integrations-core/pull/10850))

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))
* Bump base package dependency ([#10930](https://github.com/DataDog/integrations-core/pull/10930))

## 1.12.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Add runtime configuration validation ([#8878](https://github.com/DataDog/integrations-core/pull/8878))

## 1.11.0 / 2021-04-19 / Agent 7.28.0

***Added***:

* Upgrade pywin32 on Python 3 ([#8845](https://github.com/DataDog/integrations-core/pull/8845))

## 1.10.2 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 1.10.1 / 2020-12-11 / Agent 7.25.0

***Fixed***:

* Remove active_directory references from config ([#8111](https://github.com/DataDog/integrations-core/pull/8111))
* Fix pdh configuration spec ([#8106](https://github.com/DataDog/integrations-core/pull/8106))

## 1.10.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

## 1.9.1 / 2020-08-10 / Agent 7.22.0

***Fixed***:

* Update logs config service field to optional ([#7209](https://github.com/DataDog/integrations-core/pull/7209))

## 1.9.0 / 2020-06-29 / Agent 7.21.0

***Added***:

* Upgrade pywin32 to 228 ([#6980](https://github.com/DataDog/integrations-core/pull/6980))

***Fixed***:

* Fix template specs typos ([#6912](https://github.com/DataDog/integrations-core/pull/6912))

## 1.8.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.7.0 / 2020-04-04 / Agent 7.19.0

***Added***:

* Active Directory to not use agentConfig ([#5938](https://github.com/DataDog/integrations-core/pull/5938))

***Fixed***:

* Update deprecated imports ([#6088](https://github.com/DataDog/integrations-core/pull/6088))
* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))

## 1.6.0 / 2019-12-02 / Agent 7.16.0

***Added***:

* Upgrade pywin32 to 227 ([#5036](https://github.com/DataDog/integrations-core/pull/5036))

## 1.5.0 / 2019-10-11 / Agent 6.15.0

***Added***:

* Upgrade pywin32 to 225 ([#4563](https://github.com/DataDog/integrations-core/pull/4563))

## 1.4.1 / 2019-06-18 / Agent 6.13.0

***Fixed***:

* Rename lower case manifest.in ([#3858](https://github.com/DataDog/integrations-core/pull/3858))

## 1.4.0 / 2019-05-14 / Agent 6.12.0

***Added***:

* Adhere to code style ([#3483](https://github.com/DataDog/integrations-core/pull/3483))

## 1.3.0 / 2019-02-18 / Agent 6.10.0

***Added***:

* Support Python 3 ([#2975](https://github.com/DataDog/integrations-core/pull/2975))

***Fixed***:

* Fix flake8 ([#3077](https://github.com/DataDog/integrations-core/pull/3077))

## 1.2.0 / 2018-10-12 / Agent 6.6.0

***Added***:

* Pin pywin32 dependency ([#2322](https://github.com/DataDog/integrations-core/pull/2322))

## 1.1.1 / 2018-09-04 / Agent 6.5.0

***Fixed***:

* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 1.1.0 / 2018-05-11

***Fixed***:

* Remove entry_points in setup.py
* Fix broken link to sample configuration file
* Moved conf.yaml to root of folder to ensure it is consistent and shipped with the wheel
* Remove non-existent counters
* Clean-up import for `PDHBaseCheck` from `datadog-checks-base` wheel. [#1183](https://github.com/DataDog/integrations-core/issues/1183)

## 1.0.0 / 2017-12-15

***Added***:

* adds Active Directory integration.
