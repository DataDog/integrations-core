# CHANGELOG - Kafka Actions

<!-- towncrier release notes start -->

## 3.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26272](https://github.com/DataDog/integrations-core/pull/26272))

***Added***:

* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26272](https://github.com/DataDog/integrations-core/pull/26272))

## 2.13.0 / 2026-12-14

***Security***:

* Bump `pymongo` to 4.20.3 to address CVE-2026-135146. ([#26382](https://github.com/DataDog/integrations-core/pull/26382))

## 2.12.0 / 2026-11-16 / Agent 7.86.0

***Security***:

* Bump `pymongo` to 4.18.3 to address CVE-2026-106435. ([#25968](https://github.com/DataDog/integrations-core/pull/25968))

## 2.11.0 / 2026-10-21 / Agent 7.85.0

***Added***:

* Upgrade PyMongo to 4.18.2. ([#25517](https://github.com/DataDog/integrations-core/pull/25517))

## 2.10.1 / 2026-10-01

***Fixed***:

* Fix the Python requirement and test environment, which incorrectly targeted Python 3.12 even though Kafka Actions was introduced after Agent 7.72.0 moved to Python 3.13. ([#25223](https://github.com/DataDog/integrations-core/pull/25223))

## 2.10.0 / 2026-09-02 / Agent 7.84.0

***Added***:

* Emit updated topic config to the event platform after a successful update_topic_config or delete_topic_config action, so the UI reflects changes immediately without waiting for the kafka_consumer check cache to expire. ([#24967](https://github.com/DataDog/integrations-core/pull/24967))

***Fixed***:

* Fix unintended config resets by switching from deprecated alter_configs (PUT semantics) to incremental_alter_configs (PATCH semantics) in update_topic_config and delete_topic_config. ([#24967](https://github.com/DataDog/integrations-core/pull/24967))

## 2.9.0 / 2026-08-05 / Agent 7.83.0

***Security***:

* Expand the set of configuration fields protected behind integration security settings. ([#24646](https://github.com/DataDog/integrations-core/pull/24646))

***Added***:

* Update dependencies ([#24321](https://github.com/DataDog/integrations-core/pull/24321))

## 2.8.0 / 2026-07-08 / Agent 7.82.0

***Added***:

* Add earliest, latest, and timestamp-based offset support to the ``update_consumer_group_offsets`` action, along with an inactive-group precondition check and per-partition error reporting. ([#24165](https://github.com/DataDog/integrations-core/pull/24165))

***Fixed***:

* Reformat auto-generated `config_models` files following the migration of the model formatter from black to ruff. No behavior or type-contract change. ([#23588](https://github.com/DataDog/integrations-core/pull/23588))

## 2.7.2 / 2026-06-24 / Agent 7.81.0

***Fixed***:

* Fix `read_messages` hanging until the global timeout when a filter matched fewer messages than `n_messages_retrieved`. Consumption is now bounded to a snapshot of the log taken when the check starts (per-partition high watermark + `enable.partition.eof`), the default timeout is reduced from 20s to 5s, and a `hit_timeout` stat distinguishes a truncated read from a complete one. ([#24162](https://github.com/DataDog/integrations-core/pull/24162))

## 2.7.1 / 2026-06-09

***Fixed***:

* Fall back to string deserialization when schema registry magic byte is absent. ([#23951](https://github.com/DataDog/integrations-core/pull/23951))

## 2.7.0 / 2026-05-14 / Agent 7.80.0

***Added***:

* Support skipping a fixed number of bytes before deserialization through `value_skip_bytes` and `key_skip_bytes` for stripping producer-side prefixes. ([#23556](https://github.com/DataDog/integrations-core/pull/23556))

***Fixed***:

* Remove unused MessageFilter class ([#23430](https://github.com/DataDog/integrations-core/pull/23430))
* Preload protobuf well-known types (such as `google/protobuf/timestamp.proto`) into the descriptor pool so schemas that reference them deserialize correctly. ([#23431](https://github.com/DataDog/integrations-core/pull/23431))

## 2.6.0 / 2026-04-15 / Agent 7.79.0

***Added***:

* Update dependencies ([#22996](https://github.com/DataDog/integrations-core/pull/22996))
* Add raw message format with base64 encoding for key and value deserialization ([#23023](https://github.com/DataDog/integrations-core/pull/23023))
* Base64-encode binary headers and support header filtering in jq-style filters ([#23106](https://github.com/DataDog/integrations-core/pull/23106))

***Fixed***:

* Improve descriptions ([#23047](https://github.com/DataDog/integrations-core/pull/23047))
* Fix filter type coercion for numeric comparisons on protobuf int64 fields ([#23162](https://github.com/DataDog/integrations-core/pull/23162))
* Fix Avro deserialization for schemas with logical types (decimal, uuid, date, time, timestamp) that caused "Object of type ... is not JSON serializable" errors. ([#23224](https://github.com/DataDog/integrations-core/pull/23224))

## 2.5.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

***Fixed***:

* Accept list format for `kafka_connect_str` when copied from kafka_consumer config via autodiscovery ([#23115](https://github.com/DataDog/integrations-core/pull/23115))

## 2.4.1 / 2026-03-24

***Fixed***:

* Return early from consume_messages when end of partition is reached instead of waiting for timeout ([#23004](https://github.com/DataDog/integrations-core/pull/23004))

## 2.4.0 / 2026-03-18

***Added***:

* Update dependencies ([#22707](https://github.com/DataDog/integrations-core/pull/22707))
* Add support for Kerberos (GSSAPI), OAuth (OAUTHBEARER with OIDC and AWS MSK IAM), and TLS/SSL certificate authentication, matching kafka_consumer authentication options. ([#22818](https://github.com/DataDog/integrations-core/pull/22818))
* Bump `confluent-kafka` to 2.13.2 ([#22829](https://github.com/DataDog/integrations-core/pull/22829))
* Add Schema Registry support for automatic schema fetching when reading Kafka messages with protobuf, avro, or JSON schemas. ([#22867](https://github.com/DataDog/integrations-core/pull/22867))
* Add start_timestamp support for read_messages action to seek by timestamp instead of offset. ([#22893](https://github.com/DataDog/integrations-core/pull/22893))

***Fixed***:

* Fix consumer timeout when reading latest N messages by seeking back from high watermark instead of positioning at OFFSET_END ([#22797](https://github.com/DataDog/integrations-core/pull/22797))
* Use the actual Kafka message timestamp instead of current time for message_timestamp in read_messages events. ([#22895](https://github.com/DataDog/integrations-core/pull/22895))

## 2.3.0 / 2026-02-19 / Agent 7.77.0

***Added***:

* Add `enable_legacy_tags_normalization` option to preserve hyphens in tag values when set to false. ([#22303](https://github.com/DataDog/integrations-core/pull/22303))
* Bump confluent-kafka to 2.13.0 ([#22630](https://github.com/DataDog/integrations-core/pull/22630))

## 2.2.0 / 2026-02-04 / Agent 7.76.0

***Security***:

* Bump protobuf version to 6.33.5 ([#22522](https://github.com/DataDog/integrations-core/pull/22522))

## 2.1.0 / 2026-02-04 / Agent 7.75.3

***Security***:

* Bump protobuf version to 6.33.5 ([#22522](https://github.com/DataDog/integrations-core/pull/22522))

## 2.0.1 / 2026-01-06 / Agent 7.75.0

***Fixed***:

* Fix Kafka message decoding when using Protobuf with schema registry. ([#22265](https://github.com/DataDog/integrations-core/pull/22265))

## 2.0.0 / 2025-12-22

***Changed***:

* Send Kafka messages to backend as data streams events instead of regular Datadog events ([#22208](https://github.com/DataDog/integrations-core/pull/22208))

## 1.0.0 / 2025-12-22

***Added***:

* Initial Release ([#21951](https://github.com/DataDog/integrations-core/pull/21951))
