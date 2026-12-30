# CHANGELOG - gunicorn

<!-- towncrier release notes start -->

## 4.5.2 / 2026-12-22

***Fixed***:

* Document that an untrusted configuration provider may only set the command option to a single absolute path to an allowlisted program. ([#26410](https://github.com/DataDog/integrations-core/pull/26410))

## 4.5.1 / 2026-11-25

***Fixed***:

* Fix a crash when a process exits during the scan for the Gunicorn master process. ([#26087](https://github.com/DataDog/integrations-core/pull/26087))

## 4.5.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 4.4.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))

***Fixed***:

* Fix `NoSuchProcess` crash in `_get_master_proc_by_name` when a process disappears during scanning. The exception handler was calling `p.name()` on the disappeared process, which itself throws `NoSuchProcess`. Use `p.pid` instead since it is a simple attribute that does not require reading `/proc`. ([#22649](https://github.com/DataDog/integrations-core/pull/22649))

## 4.3.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 4.2.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

## 4.1.1 / 2025-07-10 / Agent 7.69.0

***Fixed***:

* Avoid logging noise while searching for the Gunicorn master process ([#19310](https://github.com/DataDog/integrations-core/pull/19310))

## 4.1.0 / 2025-04-17 / Agent 7.66.0

***Added***:

* Add NoSuchProcess exception handling during initial proc search ([#20059](https://github.com/DataDog/integrations-core/pull/20059))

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
* Upgrade psutil to 6.0.0 to fix performance issues addressed ([#18688](https://github.com/DataDog/integrations-core/pull/18688))

## 2.8.0 / 2024-09-05

***Added***:

* Bump `psutil`  version to 5.9.6 ([#18491](https://github.com/DataDog/integrations-core/pull/18491))

## 2.7.1 / 2024-08-21 / Agent 7.57.0

***Fixed***:

* Switch gunicorn to stdlib subprocess ([#18384](https://github.com/DataDog/integrations-core/pull/18384))

## 2.7.0 / 2024-03-08 / Agent 7.52.0

***Added***:

* Revert "Bump psutil version to 5.9.7 (#16547)" ([#17112](https://github.com/DataDog/integrations-core/pull/17112))

## 2.6.0 / 2024-02-16

***Added***:

* Bump `psutil` version to 5.9.7 ([#16547](https://github.com/DataDog/integrations-core/pull/16547))
* Update dependencies ([#16788](https://github.com/DataDog/integrations-core/pull/16788))

## 2.5.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 2.4.1 / 2023-08-18 / Agent 7.48.0

***Fixed***:

* Update datadog-checks-base dependency version to 32.6.0 ([#15604](https://github.com/DataDog/integrations-core/pull/15604))

## 2.4.0 / 2023-08-10

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))

## 2.3.2 / 2023-07-10 / Agent 7.47.0

***Fixed***:

* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))

## 2.3.1 / 2022-08-05 / Agent 7.39.0

***Fixed***:

* Dependency updates ([#12653](https://github.com/DataDog/integrations-core/pull/12653))

## 2.3.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

## 2.2.0 / 2022-02-19 / Agent 7.35.0

***Added***:

* Add `pyproject.toml` file ([#11357](https://github.com/DataDog/integrations-core/pull/11357))
* Upgrade psutil to 5.9.0 ([#11139](https://github.com/DataDog/integrations-core/pull/11139))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 2.1.1 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 2.1.0 / 2021-10-04 / Agent 7.32.0

***Added***:

* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

## 2.0.0 / 2021-08-22 / Agent 7.31.0

***Changed***:

* Remove messages for integrations for OK service checks ([#9888](https://github.com/DataDog/integrations-core/pull/9888))

## 1.15.0 / 2021-05-28 / Agent 7.29.0

***Added***:

* Add runtime configuration validation ([#8923](https://github.com/DataDog/integrations-core/pull/8923))

## 1.14.2 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))
* Improve readability a bit ([#8454](https://github.com/DataDog/integrations-core/pull/8454))

## 1.14.1 / 2021-01-15 / Agent 7.26.0

***Fixed***:

* Prevent raising an error if the master process no longer exists ([#8314](https://github.com/DataDog/integrations-core/pull/8314))

## 1.14.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* [doc] Add encoding in log config sample ([#7708](https://github.com/DataDog/integrations-core/pull/7708))

## 1.13.0 / 2020-09-21 / Agent 7.23.0

***Added***:

* Upgrade psutil to 5.7.2 ([#7395](https://github.com/DataDog/integrations-core/pull/7395))

## 1.12.0 / 2020-08-10 / Agent 7.22.0

***Added***:

* Add config specs ([#7258](https://github.com/DataDog/integrations-core/pull/7258))

***Fixed***:

* Update logs config service field to optional ([#7209](https://github.com/DataDog/integrations-core/pull/7209))
* Debug logs for failing to retrieve metadata, also add ability to disa… ([#7255](https://github.com/DataDog/integrations-core/pull/7255))

## 1.11.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 1.10.0 / 2020-04-04 / Agent 7.19.0

***Added***:

* Upgrade psutil to 5.7.0 ([#6243](https://github.com/DataDog/integrations-core/pull/6243))

***Fixed***:

* Update deprecated imports ([#6088](https://github.com/DataDog/integrations-core/pull/6088))
* Remove logs sourcecategory ([#6121](https://github.com/DataDog/integrations-core/pull/6121))

## 1.9.0 / 2020-01-13 / Agent 7.17.0

***Added***:

* Use lazy logging format ([#5377](https://github.com/DataDog/integrations-core/pull/5377))

## 1.8.1 / 2019-12-13 / Agent 7.16.0

***Fixed***:

* Bump psutil to 5.6.7 ([#5210](https://github.com/DataDog/integrations-core/pull/5210))

## 1.8.0 / 2019-12-02

***Added***:

* Add version metadata ([#4968](https://github.com/DataDog/integrations-core/pull/4968))

***Fixed***:

* Remove shlex ([#5064](https://github.com/DataDog/integrations-core/pull/5064))
* Upgrade psutil dependency to 5.6.5 ([#5059](https://github.com/DataDog/integrations-core/pull/5059))

## 1.7.2 / 2019-10-11 / Agent 6.15.0

***Fixed***:

* Upgrade psutil dependency to 5.6.3 ([#4442](https://github.com/DataDog/integrations-core/pull/4442))

## 1.7.1 / 2019-06-06 / Agent 6.12.0

***Fixed***:

* Fix mac compatibility ([#3853](https://github.com/DataDog/integrations-core/pull/3853))

## 1.7.0 / 2019-05-14

***Added***:

* Upgrade psutil dependency to 5.6.2 ([#3684](https://github.com/DataDog/integrations-core/pull/3684))
* Adhere to code style ([#3512](https://github.com/DataDog/integrations-core/pull/3512))

## 1.6.0 / 2019-02-18 / Agent 6.10.0

***Added***:

* Upgrade psutil ([#3019](https://github.com/DataDog/integrations-core/pull/3019))

## 1.5.0 / 2019-01-04 / Agent 6.9.0

***Added***:

* Support Python 3 ([#2752](https://github.com/DataDog/integrations-core/pull/2752))

## 1.4.0 / 2018-11-30 / Agent 6.8.0

***Added***:

* Update psutil ([#2576](https://github.com/DataDog/integrations-core/pull/2576))

## 1.3.0 / 2018-10-12 / Agent 6.6.0

***Added***:

* Upgrade psutil ([#2190](https://github.com/DataDog/integrations-core/pull/2190))

## 1.2.1 / 2018-09-04 / Agent 6.5.0

***Fixed***:

* Gunicorn intergration - fix problem with multiple master processes ([#1839](https://github.com/DataDog/integrations-core/pull/1839)) Thanks [mrmm](https://github.com/mrmm).
* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 1.2.0 / 2018-03-23

***Added***:

* add custom tag support.

## 1.1.0 / 2017-05-23

***Fixed***:

* tag all the metrics by app name, not only the service check. See [#414]

## 1.0.0 / 2017-03-22

***Added***:

* adds gunicorn integration.
