# Agent Check: Crossplane

## Overview

This check monitors [Crossplane][1] through the Datadog Agent.

Crossplane is an open source, CNCF control plane framework built on Kubernetes that lets platform teams extend the Kubernetes API to provision and manage infrastructure, cloud resources, and applications declaratively. The check collects Prometheus-format metrics exposed by the Crossplane core deployment and by Crossplane provider pods, including Upjet-based providers, over their OpenMetrics endpoints.

### What This Integration Monitors

The integration collects metrics across the following areas:

- **Controller reconciliation**: Reconcile counts, durations, errors, panics, and timeouts, active worker counts per controller, and leader election status.
- **Workqueues**: Depth, add and retry counts, queue and processing durations, and unfinished work for the work queues that feed controllers.
- **Managed resources**: Counts of managed resources by readiness and sync state, along with the time resources take to first become ready, to be first reconciled, to drift out of sync, and to be deleted.
- **Composition functions**: Request, response, and latency metrics for calls to composition functions, plus hit, miss, read, and write statistics for the function response cache.
- **Engine and resiliency**: Controllers and watches started and stopped by the Crossplane controller engine, and circuit breaker events, opens, and closes that protect composite resource watches.
- **Upjet provider resources**: External cloud API call counts and durations, reconcile delay, deletion time, and time-to-readiness for managed resources, along with Terraform CLI invocation counts, durations, and running processes for Upjet-based providers.
- **Kubernetes client, webhooks, and runtime diagnostics**: Kubernetes API client request counts, admission and conversion webhook latency and request counts, certificate watcher activity, and optional Go runtime and process metrics.

## Setup

Follow the instructions below to install and configure this check for an Agent running on a host. For containerized environments, see the [Autodiscovery integration templates][3] for guidance on applying these instructions.

### Installation

The Crossplane check is included in the [Datadog Agent][2] package.
No additional installation is needed on your server.

### Configuration

1. Edit the `crossplane.d/conf.yaml` file, in the `conf.d/` folder at the root of your Agent's configuration directory to start collecting your crossplane performance data. See the [sample crossplane.d/conf.yaml][4] for all available configuration options.

   Configure an `openmetrics_endpoint` for each Crossplane core deployment and each provider pod to monitor. By default, the check excludes the Go runtime (`collect_go_runtime_metrics`) and process (`collect_process_metrics`) metrics because of their high series count, while Kubernetes API client, webhook, and certificate watcher metrics (`collect_kubernetes_client_metrics`) are collected by default.

2. [Restart the Agent][5].

### Validation

[Run the Agent's status subcommand][6] and look for `crossplane` under the Checks section.

## Data collected

### Metrics

See [metadata.csv][7] for a list of metrics provided by this integration.

### Events

The Crossplane integration does not include any events.

### Service checks

The Crossplane integration does not include any service checks.

## Troubleshooting

Need help? Contact [Datadog support][8].


[1]: https://www.crossplane.io/
[2]: https://app.datadoghq.com/account/settings/agent/latest
[3]: https://docs.datadoghq.com/containers/kubernetes/integrations/
[4]: https://github.com/DataDog/integrations-core/blob/master/crossplane/datadog_checks/crossplane/data/conf.yaml.example
[5]: https://docs.datadoghq.com/agent/configuration/agent-commands/#start-stop-and-restart-the-agent
[6]: https://docs.datadoghq.com/agent/configuration/agent-commands/#agent-status-and-information
[7]: https://github.com/DataDog/integrations-core/blob/master/crossplane/metadata.csv
[8]: https://docs.datadoghq.com/help/
