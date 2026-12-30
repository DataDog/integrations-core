# CHANGELOG - kafka_consumer

<!-- towncrier release notes start -->

## 10.0.1 / 2026-12-22

***Fixed***:

* Make HTTP requests through the backend-neutral HTTP client. ([#26273](https://github.com/DataDog/integrations-core/pull/26273))

## 10.0.0 / 2026-11-25

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26079](https://github.com/DataDog/integrations-core/pull/26079))

***Fixed***:

* Use the shared malloc_trim helper from datadog_checks_base instead of a local copy. ([#26079](https://github.com/DataDog/integrations-core/pull/26079))

## 9.4.0 / 2026-10-29 / Agent 7.86.0

***Added***:

* Update dependencies ([#25599](https://github.com/DataDog/integrations-core/pull/25599))

***Fixed***:

* Skip configured consumer group topics that do not exist in the cluster instead of failing consumer offset collection for every group, and pick up topics and partitions created after the first check run. ([#25666](https://github.com/DataDog/integrations-core/pull/25666))
* Stop creating a librdkafka Consumer on every check run just to read the cluster ID; read it from the AdminClient metadata instead. ([#25667](https://github.com/DataDog/integrations-core/pull/25667))
* Fetch only uncached partitions when the earliest-offsets cache is fresh, so one unfetchable partition no longer bypasses the cache for all partitions. ([#25668](https://github.com/DataDog/integrations-core/pull/25668))

## 9.3.0 / 2026-10-27 / Agent 7.85.0

***Security***:

* Update boto3 to 1.43.119, which drops the Sectigo root that anchors the compromised eMudhra intermediates. ([#25797](https://github.com/DataDog/integrations-core/pull/25797))

## 9.2.2 / 2026-10-21

***Fixed***:

* Look up a consumer group's coordinator again after a `NOT_COORDINATOR` or `COORDINATOR_NOT_AVAILABLE` error. With `close_admin_client: false`, the group's offsets resume on the next check run after its coordinator moves to another broker. ([#25485](https://github.com/DataDog/integrations-core/pull/25485))

## 9.2.1 / 2026-10-13

***Fixed***:

* Avoid fetching offsets for consumer groups that do not match the configured group pattern. consumer_groups_regex patterns now match the complete group ID; patterns spanning the group/topic comma no longer select a group. ([#25232](https://github.com/DataDog/integrations-core/pull/25232))

## 9.2.0 / 2026-10-01

***Added***:

* Add the ``enable_kafka_console`` option as a replacement for ``enable_cluster_monitoring`` while preserving the old option as an alias. ([#25215](https://github.com/DataDog/integrations-core/pull/25215))
* Update dependencies ([#25284](https://github.com/DataDog/integrations-core/pull/25284))

## 9.1.1 / 2026-09-03 / Agent 7.84.0

***Fixed***:

* Skip partitions with no committed offset instead of reporting a negative offset and inflated `kafka.consumer_lag`. ([#24938](https://github.com/DataDog/integrations-core/pull/24938))

## 9.1.0 / 2026-09-02

***Added***:

* Update dependencies ([#24817](https://github.com/DataDog/integrations-core/pull/24817))

***Fixed***:

* Discard broker and log-start offsets that come back negative, instead of reporting a negative ``kafka.broker_offset`` and firing a spurious negative consumer lag event for every partition on every run. ([#24814](https://github.com/DataDog/integrations-core/pull/24814))
* Fix retention.ms and retention.bytes being dropped from topic config events when a topic has 30+ configs (e.g. tiered-storage topics). The configs were truncated because they sorted late alphabetically and the max_configs cap cut them, even though the corresponding metrics were still emitted. ([#25012](https://github.com/DataDog/integrations-core/pull/25012))

## 9.0.0 / 2026-08-05 / Agent 7.83.0

***Changed***:

* Redact Kafka Connect connector configuration with a known-safe allowlist instead of a sensitive-key denylist. Configuration keys not on the allowlist are now hidden in Kafka Connect configuration events. ([#24309](https://github.com/DataDog/integrations-core/pull/24309))

***Security***:

* Expand the set of configuration fields protected behind integration security settings. ([#24646](https://github.com/DataDog/integrations-core/pull/24646))

***Added***:

* Add connector failure trace and tracked topics to Kafka Connect configuration events. ([#24309](https://github.com/DataDog/integrations-core/pull/24309))
* Update dependencies ([#24321](https://github.com/DataDog/integrations-core/pull/24321))
* Emit a `consumer_membership` data-streams-message per consumer group with the Kafka cluster id, group id and current member ids. ([#24601](https://github.com/DataDog/integrations-core/pull/24601))

***Fixed***:

* Reduce cluster-check-runner memory churn by persisting the DSM broker timestamps cache in a compact binary format (marshal) instead of serializing it as JSON on every run. ([#24471](https://github.com/DataDog/integrations-core/pull/24471))
* Cap the total DSM broker timestamps history per cluster with a memory budget that scales the per-partition depth by partition count, bounding cluster-check-runner memory on large clusters. ([#24508](https://github.com/DataDog/integrations-core/pull/24508))

## 8.1.2 / 2026-07-23 / Agent 7.82.0

***Fixed***:

* Call malloc_trim after each run to return librdkafka's per-arena free memory to the OS and curb agent memory growth. ([#24553](https://github.com/DataDog/integrations-core/pull/24553))
* Keep the DSM broker_timestamps cache in memory and persist it at most every 5 minutes to reduce per-run allocation churn and memory growth. ([#24554](https://github.com/DataDog/integrations-core/pull/24554))

## 8.1.1 / 2026-07-17

***Fixed***:

* Cache the earliest (log-start) offset used for `kafka.topic.size` and `kafka.partition.size` across collection intervals instead of refetching it from the broker on every run. ([#24515](https://github.com/DataDog/integrations-core/pull/24515))
* Allow reusing the Kafka AdminClient and Consumer across check runs (via close_admin_client: false) to avoid unbounded agent memory growth from librdkafka thread churn. ([#24552](https://github.com/DataDog/integrations-core/pull/24552))

## 8.1.0 / 2026-07-08

***Added***:

* Add consumer group rebalance detection and membership-change counting metrics, plus partition assignor, group type, simple-group, and static-membership tags, when cluster monitoring is enabled. (DSM only) ([#23915](https://github.com/DataDog/integrations-core/pull/23915))
* Add Kafka Connect connector monitoring via the Kafka Connect REST API, including connector health metrics and configuration events. ([#24013](https://github.com/DataDog/integrations-core/pull/24013))
* Support monitoring Confluent Cloud managed connectors by pointing kafka_connect_url at the Confluent Cloud Connect REST API. ([#24033](https://github.com/DataDog/integrations-core/pull/24033))

***Fixed***:

* Fix kafka.broker_offset and kafka.topic.message_rate not being collected when enable_cluster_monitoring is true and the consumer context count exceeds max_partition_contexts. ([#24149](https://github.com/DataDog/integrations-core/pull/24149))
* Improve the accuracy of ``estimated_consumer_lag`` for consumers that are far behind: cap interpolation for offsets older than the cached broker history, use the low watermark as a floor for the lag offset when cluster monitoring is enabled, and retain a longer broker-timestamp history by compacting the cache (Visvalingam-Whyatt) and pruning samples below the lowest readable offset (the low watermark, or the earliest consumer offset when cluster monitoring is disabled) instead of evicting the oldest one. ([#24167](https://github.com/DataDog/integrations-core/pull/24167))
* Continue collecting high-watermark offsets for healthy partitions when an individual partition's offset lookup fails, instead of aborting the check. ([#24263](https://github.com/DataDog/integrations-core/pull/24263))

## 8.0.0 / 2026-06-09 / Agent 7.81.0

***Removed***:

* Remove the Data Streams live messages reading feature, which has moved to the kafka_actions integration. ([#23842](https://github.com/DataDog/integrations-core/pull/23842))

***Added***:

* Schema Registry: emit per-subject and global compatibility on the Data Streams schema payload, and stop emitting Datadog Events for broker, topic, and schema registry configurations (those payloads continue to flow to the Data Streams intake). ([#23778](https://github.com/DataDog/integrations-core/pull/23778))
* Add broker list to the cluster monitoring heartbeat payload. ([#23898](https://github.com/DataDog/integrations-core/pull/23898))
* Emit connection_error DSM event when the integration cannot connect to Kafka. ([#23902](https://github.com/DataDog/integrations-core/pull/23902))

## 7.3.0 / 2026-05-14 / Agent 7.80.0

***Added***:

* Add an `out_of_sync_broker_id` tag to the `kafka.partition.*` metrics (when `enable_cluster_monitoring` is true) identifying each assigned replica that is not in the partition's ISR. Use it to attribute under-replicated partitions to specific broker IDs. ([#23428](https://github.com/DataDog/integrations-core/pull/23428))
* Include `bootstrap_servers` in the Kafka consumer cluster monitoring heartbeat payload. ([#23475](https://github.com/DataDog/integrations-core/pull/23475))

***Fixed***:

* Filter out errored partitions from offsets_for_times results to prevent invalid offset reporting ([#23242](https://github.com/DataDog/integrations-core/pull/23242))
* Lower log level from WARN to DEBUG for the message emitted when a consumer group has offsets for a partition but no stored highwater offset (typically during leader failover). ([#23388](https://github.com/DataDog/integrations-core/pull/23388))
* When a topic's highwater offset decreases (retention wipe, topic recreation, or offset reset), purge cached (offset, timestamp) pairs whose offset is above the new highwater and switch eviction to oldest-timestamp instead of smallest-offset. Previously, stale pre-reset entries poisoned interpolation and pinned `kafka.estimated_consumer_lag` to a wall-clock value equal to how long ago the reset happened. ([#23409](https://github.com/DataDog/integrations-core/pull/23409))

## 7.2.1 / 2026-05-12 / Agent 7.79.0

***Fixed***:

* Switch cluster monitoring's earliest-offset fetch to AdminClient.list_offsets(earliest), and isolate its failures so an earliest-offset error no longer drops topic.message_rate, partition.isr, topic.config.*, and other unrelated topic-metadata metrics. ([#23580](https://github.com/DataDog/integrations-core/pull/23580))

## 7.2.0 / 2026-04-15

***Added***:

* Update dependencies ([#22996](https://github.com/DataDog/integrations-core/pull/22996))
* Send cluster monitoring heartbeat via data streams messages with context count and limit. ([#23281](https://github.com/DataDog/integrations-core/pull/23281))

***Fixed***:

* Fix consumer leak when offsets_for_times() times out, preventing a potential librdkafka crash ([#23241](https://github.com/DataDog/integrations-core/pull/23241))

## 7.1.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 7.0.0 / 2026-03-18

***Changed***:

* Broker configurations, topic configurations, and schema registry version checks are now collected in batches across multiple agent runs instead of all at once. This reduces load on large clusters but means that not all metrics are emitted in every check run. The batch sizes and refresh interval are controlled by the `kafka_configs_refresh_interval` configuration option. ([#22721](https://github.com/DataDog/integrations-core/pull/22721))

***Added***:

* Support IAM authentication for MSK clusters ([#22660](https://github.com/DataDog/integrations-core/pull/22660))
* Support oauth for schema registry ([#22665](https://github.com/DataDog/integrations-core/pull/22665))
* Update dependencies ([#22707](https://github.com/DataDog/integrations-core/pull/22707))
* Add kafka_cluster_id_override parameter to allow overriding the auto-detected cluster ID. ([#22768](https://github.com/DataDog/integrations-core/pull/22768))
* Bump `confluent-kafka` to 2.13.2 ([#22829](https://github.com/DataDog/integrations-core/pull/22829))

***Fixed***:

* Don't report negative lag when data is dropped (broker offset goes down). ([#22679](https://github.com/DataDog/integrations-core/pull/22679))
* URL-encode subject names in Schema Registry API calls to fix 404 errors for Protobuf reference subjects containing slashes. ([#22924](https://github.com/DataDog/integrations-core/pull/22924))

## 6.14.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))
* Support oauth scope and extensions ([#22560](https://github.com/DataDog/integrations-core/pull/22560))
* Kafka consumer connects to oauth provider with ca certificate in custom path ([#22602](https://github.com/DataDog/integrations-core/pull/22602))
* Bump confluent-kafka to 2.13.0 ([#22630](https://github.com/DataDog/integrations-core/pull/22630))

## 6.13.0 / 2026-02-04 / Agent 7.76.0

***Security***:

* Bump protobuf version to 6.33.5 ([#22522](https://github.com/DataDog/integrations-core/pull/22522))

## 6.12.0 / 2026-02-04 / Agent 7.75.3

***Security***:

* Bump protobuf version to 6.33.5 ([#22522](https://github.com/DataDog/integrations-core/pull/22522))

## 6.11.0 / 2026-01-21

***Added***:

* Collect kafka configuration events. ([#22378](https://github.com/DataDog/integrations-core/pull/22378))

***Fixed***:

* Fix caching logic when collecting cluster monitoring events ([#22375](https://github.com/DataDog/integrations-core/pull/22375))

## 6.10.2 / 2026-01-06 / Agent 7.75.0

***Fixed***:

* Fix Kafka message decoding when using Protobuf with schema registry. ([#22265](https://github.com/DataDog/integrations-core/pull/22265))

## 6.10.1 / 2025-12-19

***Fixed***:

* Support Protobuf messages with schema registry ([#22020](https://github.com/DataDog/integrations-core/pull/22020))

## 6.10.0 / 2025-11-26 / Agent 7.74.0

***Added***:

* Add Kafka Cluster Monitoring ([#21736](https://github.com/DataDog/integrations-core/pull/21736))
* Bump minimum version of datadog-checks-base to 37.24.0 ([#21945](https://github.com/DataDog/integrations-core/pull/21945))

## 6.9.1 / 2025-10-31 / Agent 7.73.0

***Fixed***:

* Correctly support schema registry bytes in Avro & Protobuf messages ([#21632](https://github.com/DataDog/integrations-core/pull/21632))

## 6.9.0 / 2025-10-02 / Agent 7.72.0

***Added***:

* Bump Python to 3.13 ([#21161](https://github.com/DataDog/integrations-core/pull/21161))
* Bump `confluent-kafka` to 2.11.1 ([#21259](https://github.com/DataDog/integrations-core/pull/21259))
* Bump datadog-checks-base to 37.21.0 ([#21477](https://github.com/DataDog/integrations-core/pull/21477))

***Fixed***:

* Set ruff formatting rules in pyproject.toml to inherit from the global ones of the repo. ([#21206](https://github.com/DataDog/integrations-core/pull/21206))

## 6.8.0 / 2025-09-05 / Agent 7.71.0

***Added***:

* Update dependencies ([#21217](https://github.com/DataDog/integrations-core/pull/21217))

***Fixed***:

* Improve kafka consumer highwater offset collection time ([#20716](https://github.com/DataDog/integrations-core/pull/20716))
* Improve check efficiency with many topics or partitions per consumer group when `collect_consumer_group_state` is enabled. ([#21221](https://github.com/DataDog/integrations-core/pull/21221))
* Fix undercount of contexts for the max_partition_contexts configuration option. ([#21223](https://github.com/DataDog/integrations-core/pull/21223))

## 6.7.0 / 2025-08-07 / Agent 7.70.0

***Added***:

* Add support for Avro and Protobuf formats for Data Streams messages feature. ([#20862](https://github.com/DataDog/integrations-core/pull/20862))

***Fixed***:

* data streams: Don't retrieve messages for untracked topics and cleanup consumer groups used for Data Streams messages feature. ([#20948](https://github.com/DataDog/integrations-core/pull/20948))

## 6.6.1 / 2025-07-25 / Agent 7.69.0

***Fixed***:

* Lowercase Kafka cluster in data streams messages feature. ([#20842](https://github.com/DataDog/integrations-core/pull/20842))

## 6.6.0 / 2025-07-10

***Added***:

* kafka_consumer check can retrieve messages from Kafka and log them. ([#20512](https://github.com/DataDog/integrations-core/pull/20512))

## 6.5.2 / 2025-05-15 / Agent 7.67.0

***Fixed***:

* Create new kafka consumer client only if needed when fetching highwater offsets. ([#20163](https://github.com/DataDog/integrations-core/pull/20163))

## 6.5.1 / 2025-03-06 / Agent 7.65.0

***Fixed***:

* Collect consumer state tag as string name instead of int value. ([#19744](https://github.com/DataDog/integrations-core/pull/19744))

## 6.5.0 / 2025-02-13 / Agent 7.63.0

***Added***:

* Bump OpenSSL in confluent-kafka to 3.4.1 on Windows. ([#19608](https://github.com/DataDog/integrations-core/pull/19608))

## 6.4.0 / 2025-02-12

***Added***:

* Bump the OpenSSL version in confluent-kakfa to 3.3.3 on Linux and MacOS. ([#19591](https://github.com/DataDog/integrations-core/pull/19591))

## 6.3.0 / 2025-01-25

***Added***:

* Bump version of `confluent-kafka` to 2.8.0 ([#19370](https://github.com/DataDog/integrations-core/pull/19370))
* Disable collecting consumer group state by default ([#19411](https://github.com/DataDog/integrations-core/pull/19411))

## 6.2.0 / 2025-01-16

***Added***:

* Add `tls_ciphers` param to integration ([#19334](https://github.com/DataDog/integrations-core/pull/19334))

## 6.1.0 / 2024-11-25 / Agent 7.60.0

***Security***:

* Bump confluent-kafka to 2.6.1 ([#19099](https://github.com/DataDog/integrations-core/pull/19099))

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

## 4.6.1 / 2024-09-05

***Fixed***:

* Fix a typo when writing to persistent cache to calculate the estimated consumer lag. ([#18307](https://github.com/DataDog/integrations-core/pull/18307))

## 4.6.0 / 2024-08-09 / Agent 7.57.0

***Added***:

* Update dependencies ([#18187](https://github.com/DataDog/integrations-core/pull/18187))

## 4.5.0 / 2024-07-05 / Agent 7.56.0

***Added***:

* Kafka consumer : add consumer group state as tag ([#17686](https://github.com/DataDog/integrations-core/pull/17686))

## 4.4.0 / 2024-06-11 / Agent 7.55.0

***Added***:

* Update `confluent_kafka` and `librdkafka` ([#17726](https://github.com/DataDog/integrations-core/pull/17726))

## 4.3.0 / 2024-03-22 / Agent 7.53.0

***Added***:

* Add consumer lag in seconds metric ([#16889](https://github.com/DataDog/integrations-core/pull/16889))

## 4.2.1 / 2024-02-16 / Agent 7.52.0

***Fixed***:

* Update the `log_level` in librkafka and redirect the logs ([#16677](https://github.com/DataDog/integrations-core/pull/16677))

## 4.2.0 / 2024-01-05 / Agent 7.51.0

***Added***:

* Bump the Python version from py3.9 to py3.11 ([#15997](https://github.com/DataDog/integrations-core/pull/15997))

## 4.1.4 / 2023-11-10 / Agent 7.50.0

***Fixed***:

* Attempt client connection before fetching consumer offsets ([#15951](https://github.com/DataDog/integrations-core/pull/15951))
* Bump librdkafka and confluent-kafka to v2.3.0 ([#16088](https://github.com/DataDog/integrations-core/pull/16088))

## 4.1.3 / 2023-10-11 / Agent 7.48.1

***Fixed***:

* Add ability to cache offsets and close admin client ([#15960](https://github.com/DataDog/integrations-core/pull/15960))

## 4.1.2 / 2023-09-04 / Agent 7.48.0

***Fixed***:

* Set tls_verify to string rather than boolean ([#15699](https://github.com/DataDog/integrations-core/pull/15699))
* Filter out empty consumer groups ([#15657](https://github.com/DataDog/integrations-core/pull/15657))

## 4.1.1 / 2023-08-24

***Fixed***:

* Use `_request_timeout` config parameter when querying metadata with kafka client ([#15630](https://github.com/DataDog/integrations-core/pull/15630))

## 4.1.0 / 2023-08-18

***Added***:

* Update dependencies for Agent 7.48 ([#15585](https://github.com/DataDog/integrations-core/pull/15585))

## 4.0.0 / 2023-08-10

***Changed***:

* Bump the minimum base check version ([#15427](https://github.com/DataDog/integrations-core/pull/15427))

***Added***:

* Update generated config models ([#15212](https://github.com/DataDog/integrations-core/pull/15212))

***Fixed***:

* Reduce number of consumer creations ([#15476](https://github.com/DataDog/integrations-core/pull/15476))
* Optimize highwater offset collection ([#15285](https://github.com/DataDog/integrations-core/pull/15285))
* Fix types for generated config models ([#15334](https://github.com/DataDog/integrations-core/pull/15334))
* Simplify regex compilation ([#15239](https://github.com/DataDog/integrations-core/pull/15239))

## 3.1.3 / 2023-08-14 / Agent 7.47.0

***Fixed***:

* Optimize highwater offset collection. See [#15285](https://github.com/DataDog/integrations-core/pull/15285).
* Reduce number of consumer creations. See [#15476](https://github.com/DataDog/integrations-core/pull/15476).

## 3.1.2 / 2023-07-13

***Fixed***:

* Do not check consumer_groups if the offset is invalid ([#15237](https://github.com/DataDog/integrations-core/pull/15237))

## 3.1.1 / 2023-07-10

***Fixed***:

* Fix unnecessary metrics ([#15098](https://github.com/DataDog/integrations-core/pull/15098))
* Bump the confluent-kafka version ([#14665](https://github.com/DataDog/integrations-core/pull/14665))
* Bump Python version from py3.8 to py3.9 ([#14701](https://github.com/DataDog/integrations-core/pull/14701))
* Improve performance of check ([#15106](https://github.com/DataDog/integrations-core/pull/15106))

## 3.1.0 / 2023-05-26 / Agent 7.46.0

***Added***:

* Update kafka consumer consumer_groups_regex example to be more inform… ([#14533](https://github.com/DataDog/integrations-core/pull/14533))

## 3.0.1 / 2023-04-21 / Agent 7.45.0

***Fixed***:

* Fix errors related to filtering based on user-specified consumer groups filters ([#14406](https://github.com/DataDog/integrations-core/pull/14406))
* Move all configuration validation to config class ([#14405](https://github.com/DataDog/integrations-core/pull/14405))

## 3.0.0 / 2023-04-14

***Changed***:

* Revamp Kafka consumer check ([#13918](https://github.com/DataDog/integrations-core/pull/13918))

***Added***:

* Implement regex for consumer_groups ([#14382](https://github.com/DataDog/integrations-core/pull/14382))

## 2.16.4 / 2023-03-03 / Agent 7.44.0

***Fixed***:

* Do not install gssapi and dtrace on py2 on arm macs ([#13749](https://github.com/DataDog/integrations-core/pull/13749))

## 2.16.3 / 2023-01-20 / Agent 7.43.0

***Fixed***:

* Add kafka consumer logs for more visibility ([#13679](https://github.com/DataDog/integrations-core/pull/13679))
* Disable socket wakeups for coordinate ID and consumer group offsets ([#13505](https://github.com/DataDog/integrations-core/pull/13505))

## 2.16.2 / 2022-11-22 / Agent 7.42.0

***Fixed***:

* Disable socket wakeup when sending requests ([#13221](https://github.com/DataDog/integrations-core/pull/13221))

## 2.16.1 / 2022-10-28 / Agent 7.41.0

***Fixed***:

* Update dependencies ([#13205](https://github.com/DataDog/integrations-core/pull/13205))
* Fix sensitive client_secret config specification ([#12983](https://github.com/DataDog/integrations-core/pull/12983))

## 2.16.0 / 2022-09-16 / Agent 7.40.0

***Added***:

* Put lag in seconds behind a feature flag ([#12942](https://github.com/DataDog/integrations-core/pull/12942))

***Fixed***:

* Bump dependencies for 7.40 ([#12896](https://github.com/DataDog/integrations-core/pull/12896))

## 2.15.4 / 2022-09-09

***Fixed***:

* Fix support for OAUTHBEARER SASL mechanism ([#12891](https://github.com/DataDog/integrations-core/pull/12891))

## 2.15.3 / 2022-08-05 / Agent 7.39.0

***Fixed***:

* Handle errors getting producer offset ([#12648](https://github.com/DataDog/integrations-core/pull/12648))

## 2.15.2 / 2022-06-27 / Agent 7.38.0

***Fixed***:

* Fix failed reading and writing to cache when file is too long ([#12109](https://github.com/DataDog/integrations-core/pull/12109))
* Remove unnecessary agent cache implementation ([#12083](https://github.com/DataDog/integrations-core/pull/12083))

## 2.15.1 / 2022-05-31 / Agent 7.37.0

***Fixed***:

* Does not fail reading and writing to cache when file is too long ([#12109](https://github.com/DataDog/integrations-core/pull/12109))

## 2.15.0 / 2022-05-15

***Added***:

* Add new lag in seconds metric ([#11861](https://github.com/DataDog/integrations-core/pull/11861))

## 2.14.0 / 2022-04-05 / Agent 7.36.0

***Added***:

* Add gssapi as a dependency ([#11725](https://github.com/DataDog/integrations-core/pull/11725))
* Add metric_patterns options to filter all metric submission by a list of regexes ([#11695](https://github.com/DataDog/integrations-core/pull/11695))

## 2.13.0 / 2022-02-19 / Agent 7.35.0

***Added***:

* Add `pyproject.toml` file ([#11378](https://github.com/DataDog/integrations-core/pull/11378))

***Fixed***:

* Fix namespace packaging on Python 2 ([#11532](https://github.com/DataDog/integrations-core/pull/11532))

## 2.12.3 / 2022-01-08 / Agent 7.34.0

***Fixed***:

* Add comment to autogenerated model files ([#10945](https://github.com/DataDog/integrations-core/pull/10945))

## 2.12.2 / 2021-12-29

***Fixed***:

* Call correct method when sending events ([#10960](https://github.com/DataDog/integrations-core/pull/10960))

## 2.12.1 / 2021-10-04 / Agent 7.32.0

***Fixed***:

* Bump minimum base package ([#10325](https://github.com/DataDog/integrations-core/pull/10325))

## 2.12.0 / 2021-10-04

***Added***:

* Update dependencies ([#10258](https://github.com/DataDog/integrations-core/pull/10258))

## 2.11.0 / 2021-09-30

***Added***:

* Manually create a `ssl.SSLContext` object for the Kafka client to use ([#10284](https://github.com/DataDog/integrations-core/pull/10284))
* Disable generic tags ([#10027](https://github.com/DataDog/integrations-core/pull/10027))

***Fixed***:

* Remove unused ssl_context documentation ([#10152](https://github.com/DataDog/integrations-core/pull/10152))
* Lazily create client on legacy implementation ([#9981](https://github.com/DataDog/integrations-core/pull/9981))

## 2.10.0 / 2021-08-22 / Agent 7.31.0

***Added***:

* Use `display_default` as a fallback for `default` when validating config models ([#9739](https://github.com/DataDog/integrations-core/pull/9739))

***Fixed***:

* Correctly handle errors during initialization + code refactor ([#9626](https://github.com/DataDog/integrations-core/pull/9626))

## 2.9.0 / 2021-05-28 / Agent 7.29.0

***Added***:

* Add runtime configuration validation ([#8942](https://github.com/DataDog/integrations-core/pull/8942))

***Fixed***:

* Fix zk_connect_str type ([#9368](https://github.com/DataDog/integrations-core/pull/9368))

## 2.8.6 / 2021-04-20 / Agent 7.28.0

***Fixed***:

* Fix warning log format ([#9192](https://github.com/DataDog/integrations-core/pull/9192))
* Provide better error message when api version cannot be determined ([#9186](https://github.com/DataDog/integrations-core/pull/9186))

## 2.8.5 / 2021-04-19

***Fixed***:

* Fix partition check ([#9117](https://github.com/DataDog/integrations-core/pull/9117))

## 2.8.4 / 2021-04-05

***Fixed***:

* Handle missing partitions and better logging ([#9089](https://github.com/DataDog/integrations-core/pull/9089))
* Add more logging ([#8795](https://github.com/DataDog/integrations-core/pull/8795))

## 2.8.3 / 2021-03-07 / Agent 7.27.0

***Fixed***:

* Rename config spec example consumer option `default` to `display_default` ([#8593](https://github.com/DataDog/integrations-core/pull/8593))
* Bump minimum base package version ([#8443](https://github.com/DataDog/integrations-core/pull/8443))

## 2.8.2 / 2021-01-25 / Agent 7.26.0

***Fixed***:

* Make 'Context limit reached' message a warning ([#8254](https://github.com/DataDog/integrations-core/pull/8254))
* Correct default template usage ([#8233](https://github.com/DataDog/integrations-core/pull/8233))

## 2.8.1 / 2020-12-15 / Agent 7.25.0

***Fixed***:

* Use spec template ([#8192](https://github.com/DataDog/integrations-core/pull/8192))

## 2.8.0 / 2020-12-11

***Added***:

* Add Kafka Consumer spec ([#8108](https://github.com/DataDog/integrations-core/pull/8108))

***Fixed***:

* Update deprecation notice ([#8161](https://github.com/DataDog/integrations-core/pull/8161))

## 2.7.0 / 2020-10-31 / Agent 7.24.0

***Added***:

* Support Windows ([#7781](https://github.com/DataDog/integrations-core/pull/7781))
* Collect version metadata ([#6556](https://github.com/DataDog/integrations-core/pull/6556))

***Fixed***:

* Update kafka-python to 2.0.2 ([#7718](https://github.com/DataDog/integrations-core/pull/7718))

## 2.6.1 / 2020-09-21 / Agent 7.23.0

***Fixed***:

* lazy initialisation of kafka_consumer client ([#7432](https://github.com/DataDog/integrations-core/pull/7432))

## 2.6.0 / 2020-07-27 / Agent 7.22.0

***Added***:

* Smaller batches when fetching highwater offsets ([#7093](https://github.com/DataDog/integrations-core/pull/7093))

***Fixed***:

* Limit the number of reported contexts ([#7084](https://github.com/DataDog/integrations-core/pull/7084))

## 2.5.0 / 2020-05-17 / Agent 7.20.0

***Added***:

* Allow optional dependency installation for all checks ([#6589](https://github.com/DataDog/integrations-core/pull/6589))

## 2.4.0 / 2020-02-22 / Agent 7.18.0

***Added***:

* Re-enable `kafka_client_api_version` option ([#5726](https://github.com/DataDog/integrations-core/pull/5726))
* Use top-level kafka imports to be more future-proof ([#5702](https://github.com/DataDog/integrations-core/pull/5702))
* Upgrade kafka-python to 2.0.0 ([#5696](https://github.com/DataDog/integrations-core/pull/5696))

***Fixed***:

* Anticipate potential bug when instantiating the Kafka admin client ([#5464](https://github.com/DataDog/integrations-core/pull/5464))

## 2.3.0 / 2020-01-28 / Agent 7.17.0

***Added***:

* Update imports for newer versions of kafka-python ([#5489](https://github.com/DataDog/integrations-core/pull/5489))

## 2.2.0 / 2020-01-13

***Added***:

* Use lazy logging format ([#5398](https://github.com/DataDog/integrations-core/pull/5398))
* Use lazy logging format ([#5377](https://github.com/DataDog/integrations-core/pull/5377))

***Fixed***:

* Fix `kafka_client_api_version` ([#5007](https://github.com/DataDog/integrations-core/pull/5007))

## 2.1.1 / 2019-11-27 / Agent 7.16.0

***Fixed***:

* Handle missing partitions ([#5035](https://github.com/DataDog/integrations-core/pull/5035))
* Handle topics set to empty dict ([#4974](https://github.com/DataDog/integrations-core/pull/4974))
* Fix error on missing config ([#4959](https://github.com/DataDog/integrations-core/pull/4959))

## 2.1.0 / 2019-10-09 / Agent 6.15.0

***Added***:

* Add support for fetching consumer offsets stored in Kafka to `monitor_unlisted_consumer_groups` ([#3957](https://github.com/DataDog/integrations-core/pull/3957)) Thanks [jeffwidman](https://github.com/jeffwidman).

## 2.0.1 / 2019-08-27 / Agent 6.14.0

***Fixed***:

* Fix logger call during exceptions ([#4440](https://github.com/DataDog/integrations-core/pull/4440))

## 2.0.0 / 2019-08-24

***Changed***:

* Drop `source:kafka` from tags. ([#4400](https://github.com/DataDog/integrations-core/pull/4400)) Thanks [jeffwidman](https://github.com/jeffwidman).
* Remove rarely used zookeeper-specific min collection interval ([#4269](https://github.com/DataDog/integrations-core/pull/4269)) Thanks [jeffwidman](https://github.com/jeffwidman).

***Added***:

* Force initial population of the cluster cache ([#4394](https://github.com/DataDog/integrations-core/pull/4394)) Thanks [jeffwidman](https://github.com/jeffwidman).
* Add flag `monitor_all_broker_highwatermarks`, refactor ([#4385](https://github.com/DataDog/integrations-core/pull/4385)) Thanks [jeffwidman](https://github.com/jeffwidman).
* Better manage partitions that are in the middle of failover ([#4382](https://github.com/DataDog/integrations-core/pull/4382)) Thanks [jeffwidman](https://github.com/jeffwidman).
* Document kafka_client_api_version ([#4381](https://github.com/DataDog/integrations-core/pull/4381)) Thanks [jeffwidman](https://github.com/jeffwidman).
* Make the Zookeeper client instance long-lived ([#4378](https://github.com/DataDog/integrations-core/pull/4378)) Thanks [jeffwidman](https://github.com/jeffwidman).
* Document that fetching consumer offsets from Zookeeper is deprecated ([#4272](https://github.com/DataDog/integrations-core/pull/4272)) Thanks [jeffwidman](https://github.com/jeffwidman).
* Cleanup pointless retries that query the wrong brokers / duplicate kafka-python functionality ([#4271](https://github.com/DataDog/integrations-core/pull/4271)) Thanks [jeffwidman](https://github.com/jeffwidman).
* Bump Kazoo to 2.6.1 to pull in some minor bugfixes ([#4260](https://github.com/DataDog/integrations-core/pull/4260)) Thanks [jeffwidman](https://github.com/jeffwidman).
* Remove unnecessary constants and cleanup error handling ([#4256](https://github.com/DataDog/integrations-core/pull/4256)) Thanks [jeffwidman](https://github.com/jeffwidman).

***Fixed***:

* Fix kafka_consumer python3 compatibility check regression ([#4387](https://github.com/DataDog/integrations-core/pull/4387))

## 1.10.0 / 2019-06-19 / Agent 6.13.0

***Added***:

* Refactor check to support different versions easily ([#3929](https://github.com/DataDog/integrations-core/pull/3929))

## 1.9.2 / 2019-06-04 / Agent 6.12.0

***Fixed***:

* Fix example conf file ([#3860](https://github.com/DataDog/integrations-core/pull/3860))

## 1.9.1 / 2019-06-01

***Fixed***:

* Fix code style ([#3838](https://github.com/DataDog/integrations-core/pull/3838))
* Handle empty topics and partitions ([#3807](https://github.com/DataDog/integrations-core/pull/3807))

## 1.9.0 / 2019-05-14

***Added***:

* Adhere to code style ([#3523](https://github.com/DataDog/integrations-core/pull/3523))

***Fixed***:

* Fix kafka_consumer conf file ([#3757](https://github.com/DataDog/integrations-core/pull/3757))

## 1.8.1 / 2019-03-29 / Agent 6.11.0

***Fixed***:

* Properly cache zookeeper connection strings ([#3333](https://github.com/DataDog/integrations-core/pull/3333))

## 1.8.0 / 2019-03-08

***Added***:

* Add support for SASL_PLAINTEXT authentication with Kafka broker ([#3056](https://github.com/DataDog/integrations-core/pull/3056))

## 1.7.0 / 2019-02-18 / Agent 6.10.0

***Added***:

* Finish Python 3 Support ([#2912](https://github.com/DataDog/integrations-core/pull/2912))

***Fixed***:

* Resolve flake8 issues ([#3060](https://github.com/DataDog/integrations-core/pull/3060))

## 1.6.0 / 2019-01-04 / Agent 6.9.0

***Added***:

* [kafka_consumer] Bump vendored kazoo to 2.6.0 ([#2729](https://github.com/DataDog/integrations-core/pull/2729)) Thanks [jeffwidman](https://github.com/jeffwidman).
* [kafka_consumer] Bump kafka-python to 1.4.4 ([#2728](https://github.com/DataDog/integrations-core/pull/2728)) Thanks [jeffwidman](https://github.com/jeffwidman).

## 1.5.0 / 2018-11-30 / Agent 6.8.0

***Added***:

* Support Python 3 ([#2648](https://github.com/DataDog/integrations-core/pull/2648))

## 1.4.1 / 2018-09-04 / Agent 6.5.0

***Fixed***:

* Add data files to the wheel package ([#1727](https://github.com/DataDog/integrations-core/pull/1727))

## 1.4.0 / 2018-06-04

***Changed***:

* Bump to kafka-python 1.4.3 ([#1627](https://github.com/DataDog/integrations-core/pull/1627)) Thanks [jeffwidman](https://github.com/jeffwidman).

## 1.3.0 / 2018-03-23

***Added***:

* Add SSL as a connect option.
* Add custom tag support.

## 1.2.2 / 2018-02-13

***Fixed***:

* Check explicitly that node_id is None instead of 0 ([#1022](https://github)com/DataDog/integrations-core/issues1022)

## 1.2.1 / 2017-11-29

***Fixed***:

* Use instance key to retrieve cached kafka_client, See [#904](https://github.com/DataDog/integrations-core/issues/904)

## 1.2.0 / 2017-11-21

***Added***:

* Support collection of consumer offsets from Kafka, in addition to ZK ([#654](https://github)com/DataDog/integrations-core/issues/654)

## 1.1.0 / 2017-10-10

***Added***:

* discovery of groups, topics and partitions ([#633](https://github.com/DataDog/integrations-core/issues/633) (Thanks [@jeffwidman](https://github)com/jeffwidman))

***Fixed***:

* set upper bound on number of contexts. Submit "broker available" metrics ([#753](https://github)com/DataDog/integrations-core/issues/753)
* Remove usage of `AgentCheck.read_config` (deprecated method) ([#733](https://github)com/DataDog/integrations-core/issues/733)

## 1.0.2 / 2017-08-28

***Added***:

* Bump Kazoo dependency to 2.4.0 ([#623](https://github.com/DataDog/integrations-core/issues/623), thanks [@jeffwidman](https://github)com/jeffwidman)
* Bump kafka-python to 1.3.4 ([#684](https://github.com/DataDog/integrations-core/issues/684), thanks [@jeffwidman](https://github)com/jeffwidman)
* Switch ZK example from string to list ([#624](https://github.com/DataDog/integrations-core/issues/624), thanks [@jeffwidman](https://github)com/jeffwidman)

## 1.0.1 / 2017-04-24

***Changed***:

* bumping kafka-python to 0.3.3 ([#272](https://github.com/DataDog/integrations-core/issues/272) (Thanks [@jeffwidman](https://github)com/jeffwidman))

## 1.0.0 / 2017-03-22

***Added***:

* adds kafka_consumer integration.
