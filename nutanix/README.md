# Agent Check: Nutanix

## Overview

This check collects CPU, memory, storage, and I/O performance metrics from your Nutanix clusters, hosts, and VMs. It also collects operational activity data from Prism Central, including events, tasks, audits, and alerts.

This integration requires Nutanix API v4.0 or later, available through Prism Central.

## Setup

### Installation

The Nutanix check is included in the [Datadog Agent][1] package, so you don't need to install anything else on your server.

### Configuration

1. In Prism Central, create a user with the `Prism Viewer` role.
2. Edit the `nutanix.d/conf.yaml` file in the `conf.d/` folder at the root of your [Agent's configuration directory][2]. See the [sample nutanix.d/conf.yaml][3] for all available configuration options.
3. [Restart the Agent][4] to start sending Nutanix metrics and activity data to Datadog.

A single Agent instance connected to Prism Central monitors all clusters, hosts, and VMs managed by that Prism Central.

**Note**: The default collection interval is 120 seconds. In practice, setting the interval to 60 seconds or higher results in more reliable and consistent metric collection.

### Validation

Run the [Agent's status subcommand][5] and look for `nutanix` under the Checks section.

## Data Collected

### Metrics

See [metadata.csv][6] for a list of metrics provided by this check.

The integration collects metrics across three resource types, each prefixed with its resource name:

- **Cluster** (`nutanix.cluster.*`): Storage capacity and usage, CPU and memory allocation, I/O performance, health score, VM counts
- **Host** (`nutanix.host.*`): Per-host CPU, memory, storage, and controller I/O metrics
- **VM** (`nutanix.vm.*`): Per-VM CPU, memory, disk, network, and storage tier metrics

A `nutanix.health.up` metric reports Prism Central connectivity status (`1` for reachable, `0` otherwise).

#### Collecting activity data

The integration collects operational activity data from Prism Central by default. Each activity type can be toggled independently in the `nutanix.d/conf.yaml` file:

- `collect_events`: Prism Central events (default: `true`)
- `collect_alerts`: Alerts with severity information (default: `true`)
- `collect_tasks`: Infrastructure tasks, parent tasks only (default: `true`)
  - `collect_subtasks`: Include subtasks alongside parent tasks (default: `false`)
- `collect_audits`: User audit logs (default: `true`)

#### Task metrics

When `collect_tasks` is enabled, each check run also counts the Prism Central tasks that are running or queued right now:

- `nutanix.task.running` and `nutanix.task.queued`: the number of tasks in each state.
- `nutanix.task.running.max_age` and `nutanix.task.queued.max_age`: seconds since the oldest task in that state started (running) or was created (queued), measured with the Agent's clock.

The metrics are tagged by `ntnx_cluster_name` and `ntnx_task_operation`, never by task ID. A task linked to several clusters counts once in each, so summing across clusters can count it more than once. Subtasks are included only with `collect_subtasks: true`. Only cluster, host, and VM filters in `resource_filters` apply; filters on task properties, such as status, affect task events only. As with task events, a task that involves any excluded cluster, host, or VM is left out entirely. When a cluster and operation has no tasks left in a state, its metrics report 0 once and then stop.

For example, this monitor alerts when a task has been running for more than an hour:

```text
max(last_5m):max:nutanix.task.running.max_age{*} by {ntnx_cluster_name,ntnx_task_operation} > 3600
```

### Events

This check collects activity data from Prism Central and emits it as Datadog events. Each activity type is identified by the `ntnx_type` tag:

- `ntnx_type:event`: Prism Central events
- `ntnx_type:alert`: Prism Central alerts
- `ntnx_type:task`: Prism Central tasks
- `ntnx_type:audit`: Prism Central audits

Use the `collect_events`, `collect_alerts`, `collect_tasks`, and `collect_audits` parameters in the [sample nutanix.d/conf.yaml][3] to toggle each activity type.

**Note**: By default, only parent tasks are collected. Set `collect_subtasks: true` to include subtasks.

**Alert lifecycle.** Alerts are reconciled against Prism Central's unresolved-alerts API on every check cycle. While an alert is open, a heartbeat event (`msg_title: Alert: ...`) is emitted each cycle so event-based monitors stay firing; the first occurrence acts as the creation event. Transition events are emitted when an alert is acknowledged or reopened, and a resolution event is emitted when the alert is resolved or deleted. All events for the same alert share `aggregation_key=nutanix-alert-<extId>`, which collapses them into a single entry in the Events Explorer.

**Agent restart.** The integration is stateless across restarts. On startup it fetches all currently-unresolved alerts and re-emits a heartbeat event for each; `aggregation_key` collapses these duplicates with any prior events. State changes (acknowledgement, reopening) that happen during Agent downtime are not retroactively emitted as transition events. The next check cycle picks up the current state and proceeds normally.

**Building metric-based monitors for alerts.** The state of an alert is captured by `nutanix.alert.open` and `nutanix.alert.acknowledged` (gauges). `nutanix.alert.resolved` is a `count` of resolution transitions, not a state. Recommended patterns:

- Active alerts: `avg:nutanix.alert.open{*}.default_zero() > 0` by `ntnx_alert_ext_id`.
- Active or acknowledged: `avg:nutanix.alert.open{*} + avg:nutanix.alert.acknowledged{*}` with `default_zero` and threshold `> 0`, grouped by `ntnx_alert_ext_id`.
- Resolution rate: `sum:nutanix.alert.resolved{*}.as_count()` for dashboards or backlog monitors.

Because `nutanix.alert.resolved` is a count, do not subtract it from the open or acknowledged gauges; an alert can transition from resolved back to open with the same `ntnx_alert_ext_id`, and `.open` alone is the correct state signal.

### Service Checks

The integration does not emit any service checks.

## Billing

Datadog bills each Nutanix host and each VM that the integration collects as an infrastructure host. Prism Central is not billed, but its VM is billed like any other VM if it runs on a monitored cluster.

A VM that also runs the Datadog Agent is billed once, provided that the Agent's hostname matches the hostname the integration reports for that VM: the VM name in Prism Central, after any `hostname_transform`. If the names differ, Datadog sees two hosts and bills both. See [Duplicate hostnames](#duplicate-hostnames) to align them.

For billing questions, contact your [Customer Success Manager][8].

### Excluding hosts and VMs from billing

Hosts and VMs that the integration does not collect are not billed. To exclude them, add `resource_filters` under each instance in `nutanix.d/conf.yaml`:

```yaml
resource_filters:
  - resource: vm
    property: name
    type: exclude
    patterns:
      - '^test-'
  - resource: host
    property: hostName
    type: exclude
    patterns:
      - '^standby-'
  - resource: cluster
    property: name
    type: exclude
    patterns:
      - '^lab-'
```

- Excluding a host also excludes every VM running on that host.
- Excluding a cluster excludes all of its hosts and VMs.
- By default, only powered-on VMs are collected. See [VM collection](#vm-collection).

See [Filtering resources](#filtering-resources) for the full filter syntax.

### Infrastructure Basic

To report Nutanix hosts and VMs as Infrastructure Basic hosts, see [Configure Basic mode for virtualization integrations][9]. If your plan does not include Infrastructure Basic, hosts and VMs reported in basic mode are billed as standard infrastructure hosts.

## Troubleshooting

### VM collection

By default, the integration only collects VMs with `powerState: ON`. To collect VMs in other power states (`OFF`, `PAUSED`), add an explicit `powerState` VM filter in `resource_filters`:

```yaml
resource_filters:
  - resource: vm
    property: powerState
    patterns:
      - '.*'
```

Other VM filters (e.g., by name) do not override this default. Only a `powerState` filter does.

### Category tags

Nutanix categories are attached as tags to metrics. By default, the integration only collects `USER` category tags. To include `SYSTEM` or `INTERNAL` categories, add an explicit category filter in `resource_filters`.

To collect `SYSTEM` and `INTERNAL` categories alongside `USER`:

```yaml
resource_filters:
  - resource: category
    property: type
    patterns:
      - '^SYSTEM$'
      - '^INTERNAL$'
      - '^USER$'
```

Category tags use the Nutanix category key as the tag name (e.g., `Environment:Production`). Set `prefix_category_tags: true` to prefix them with `ntnx_` (e.g., `ntnx_Environment:Production`) to avoid collisions with existing Datadog tags.

### Cluster capacity planning

Cluster-level capacity metrics (such as `cluster.cpu.total_cores`, `cluster.cpu.vcpus_allocated`, `cluster.memory.allocated_bytes`) aggregate resources from all hosts and VMs. By default, all resources contribute regardless of `resource_filters`. This gives a complete view of provisioned capacity. Set `exclude_filtered_resources_from_cluster_capacity: true` to count only resources that pass filter checks.

### Duplicate hostnames

The Nutanix API does not expose the real hostname of VMs. VM metrics use the VM name from Prism Central as the hostname. If the Datadog Agent is installed on a Nutanix VM, its auto-detected hostname may differ from the VM name, causing duplicate hosts in Datadog. To fix this, set `hostname` in `datadog.yaml` (or the `DD_HOSTNAME` environment variable) to match the VM name in Prism Central.

### Filtering resources

Use the `resource_filters` option to control which resources are collected. Each filter requires a `resource` type, a `property` (the API field name to match against), and a list of regex `patterns`. Optionally, set `type` (`include` or `exclude`, default: `include`). Exclude filters take precedence over include filters.

Supported resource types: `cluster`, `host`, `vm`, `event`, `task`, `alert`, `audit`, `category`. Nested properties are supported using `/` as a separator (e.g., `userReference/name`). **Note**: Hosts use `hostName` as the API field for the host name, not `name`.

```yaml
resource_filters:
  - resource: cluster
    property: name
    patterns:
      - '^prod-'
  - resource: host
    property: hostName
    type: exclude
    patterns:
      - '^standby-'
  - resource: alert
    property: severity
    patterns:
      - '^WARNING$'
      - '^CRITICAL$'
```

Need help? Contact [Datadog support][7].

[1]: https://app.datadoghq.com/account/settings/agent/latest
[2]: https://docs.datadoghq.com/agent/guide/agent-configuration-files/#agent-configuration-directory
[3]: https://github.com/DataDog/integrations-core/blob/master/nutanix/datadog_checks/nutanix/data/conf.yaml.example
[4]: https://docs.datadoghq.com/agent/guide/agent-commands/#start-stop-and-restart-the-agent
[5]: https://docs.datadoghq.com/agent/guide/agent-commands/#agent-status-and-information
[6]: https://github.com/DataDog/integrations-core/blob/master/nutanix/metadata.csv
[7]: https://docs.datadoghq.com/help/
[8]: mailto:success@datadoghq.com
[9]: https://docs.datadoghq.com/agent/configuration/infrastructure-modes/#configure-basic-mode-for-virtualization-integrations
