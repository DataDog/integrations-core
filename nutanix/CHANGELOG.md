# CHANGELOG - Nutanix

<!-- towncrier release notes start -->

## 2.0.0 / 2026-12-22

***Changed***:

* Bump minimum version of base check to 38.11.0. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

***Added***:

* A URL with an unsupported scheme now logs a connection failure instead of an unexpected error. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))
* Use the backend-neutral HTTP client, so HTTP requests and their errors no longer depend on `requests`. ([#26143](https://github.com/DataDog/integrations-core/pull/26143))

***Fixed***:

* Resume event, task, and audit collection from the persisted cursor after an Agent restart instead of from the last collection interval. ([#26423](https://github.com/DataDog/integrations-core/pull/26423))

## 1.7.0 / 2026-08-05 / Agent 7.83.0

***Added***:

* Add support for `infrastructure_mode`. ([#24667](https://github.com/DataDog/integrations-core/pull/24667))

## 1.6.0 / 2026-07-08 / Agent 7.82.0

***Added***:

* Add high availability (HA) support. ([#24161](https://github.com/DataDog/integrations-core/pull/24161))
* Add the ``collect_resource_ids_as_tags`` option to tag infrastructure metrics with Nutanix resource extIds. ([#24303](https://github.com/DataDog/integrations-core/pull/24303))

## 1.5.0 / 2026-06-10 / Agent 7.81.0

***Added***:

* Track each Nutanix alert through its lifecycle (open, acknowledged, resolved) with dedicated metrics, transition events, and a default monitor template. ([#23538](https://github.com/DataDog/integrations-core/pull/23538))

## 1.4.0 / 2026-06-09

***Added***:

* Add `hostname_transform` config option to transform all Nutanix hostnames (hosts and VMs) to uppercase, lowercase, or leave them unchanged. ([#23769](https://github.com/DataDog/integrations-core/pull/23769))

***Fixed***:

* Skip hosts, VMs, and clusters missing an `extId` or name, and log a warning. ([#23612](https://github.com/DataDog/integrations-core/pull/23612))

## 1.3.0 / 2026-05-14 / Agent 7.80.0

***Added***:

* Add resource state tagging to filter dashboards on availability and health: `ntnx_maintenance_state` and `ntnx_connection_state` for hosts, `ntnx_power_state` for VMs, `ntnx_operation_mode` for clusters, and `ntnx_disk_status` for host storage metrics. ([#23578](https://github.com/DataDog/integrations-core/pull/23578))

***Fixed***:

* Fix `nutanix.vm.disk_capacity_bytes` to report allocated disk capacity per VM. ([#23583](https://github.com/DataDog/integrations-core/pull/23583))
* Always emit `ntnx_host_type`, `ntnx_hypervisor_type`, and `ntnx_node_status` tags, with `$unknown` as the fallback when the source field is missing. ([#23609](https://github.com/DataDog/integrations-core/pull/23609))

## 1.2.0 / 2026-04-15 / Agent 7.79.0

***Added***:

* Improve check summary logging ([#22815](https://github.com/DataDog/integrations-core/pull/22815))
* Add `exclude_filtered_resources_from_cluster_capacity` option to control whether filtered resources contribute to cluster capacity metrics. ([#22997](https://github.com/DataDog/integrations-core/pull/22997))
* Collect prism central version metadata ([#23071](https://github.com/DataDog/integrations-core/pull/23071))
* Improve configuration validation with stricter type checking and clearer error messages. ([#23304](https://github.com/DataDog/integrations-core/pull/23304))

## 1.1.0 / 2026-04-01 / Agent 7.78.0

***Added***:

* Add support for security validation in models ([#23109](https://github.com/DataDog/integrations-core/pull/23109))

## 1.0.1 / 2026-03-18 / Agent 7.77.0

***Fixed***:

* Fix categories collection for clusters ([#22836](https://github.com/DataDog/integrations-core/pull/22836))

## 1.0.0 / 2026-03-06

***Added***:

* Initial Release ([#22086](https://github.com/DataDog/integrations-core/pull/22086)), ([#22809](https://github.com/DataDog/integrations-core/pull/22809))
