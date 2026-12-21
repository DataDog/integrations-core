# Agent Check: Crossplane

## Overview

This check monitors [Crossplane][1] through the Datadog Agent.

Crossplane is an open source, CNCF control plane framework built on Kubernetes that lets platform teams extend the Kubernetes API to provision and manage infrastructure, cloud resources, and applications declaratively. The check collects Prometheus-format metrics exposed by the Crossplane core deployment and by Crossplane provider pods, including Upjet-based providers, over their OpenMetrics endpoints.

### What this integration monitors

The integration collects metrics across the following areas:

- **Controller reconciliation**: Reconcile counts, durations, errors, panics, and timeouts, active worker counts per controller, and leader election status.
- **Workqueues**: Depth, add and retry counts, queue and processing durations, and unfinished work for the work queues that feed controllers.
- **Managed resources**: Counts of managed resources by readiness and sync state, along with the time resources take to first become ready, to be first reconciled, to drift out of sync, and to be deleted.
- **Composition functions**: Request, response, and latency metrics for calls to composition functions, plus hit, miss, read, and write statistics for the function response cache.
- **Engine and resiliency**: Controllers and watches started and stopped by the Crossplane controller engine, and circuit breaker events, opens, and closes that protect composite resource watches.
- **Upjet provider resources**: External cloud API call counts and durations, reconcile delay, deletion time, and time-to-readiness for managed resources, along with Terraform CLI invocation counts, durations, and running processes for Upjet providers that run the Terraform CLI.
- **Kubernetes client, webhooks, and runtime diagnostics**: Kubernetes API client request counts, admission and conversion webhook latency and request counts, certificate watcher activity, and optional Go runtime and process metrics.

## Setup

Crossplane runs on Kubernetes, so you usually configure the check with [Autodiscovery integration templates][3] on the Crossplane core pod and on each provider pod.

### Installation

The Crossplane check is included in the [Datadog Agent][2] package.
No additional installation is needed on your server.

### Configuration

#### Metric collection

Follow the [Crossplane metrics guide][9] to expose metrics on the Crossplane core pod and on provider pods. The core pod (container `crossplane`) and provider pods (container `package-runtime`), including Upjet-based providers, serve Prometheus-format metrics at `/metrics` on port `8080` by default.

Configure the check with [Autodiscovery annotations][3]. The Crossplane Helm chart applies its `customAnnotations` value to both the core and RBAC manager pods, which both serve metrics on port `8080`, so the check collects from both. The `kube_deployment` tag tells them apart. Set the annotation for both pods in `customAnnotations`:

```yaml
customAnnotations:
  ad.datadoghq.com/crossplane.checks: |
    {
      "crossplane": {
        "init_config": {},
        "instances": [{"openmetrics_endpoint": "http://%%host%%:8080/metrics"}]
      }
    }
```

On provider pods, set it in a `DeploymentRuntimeConfig` and reference it from each provider's `runtimeConfigRef`:

```yaml
apiVersion: pkg.crossplane.io/v1beta1
kind: DeploymentRuntimeConfig
metadata:
  name: datadog
spec:
  deploymentTemplate:
    spec:
      selector: {}
      template:
        metadata:
          annotations:
            ad.datadoghq.com/package-runtime.checks: |
              {
                "crossplane": {
                  "init_config": {},
                  "instances": [{"openmetrics_endpoint": "http://%%host%%:8080/metrics"}]
                }
              }
```

Every provider exposes the same metric names, so map the `pkg.crossplane.io/provider` pod label to a `crossplane_provider` tag to tell providers apart. See [Kubernetes tag extraction][10] for how to map pod labels to tags.

For example, with the Datadog Helm chart:

```yaml
datadog:
  podLabelsAsTags:
    pkg.crossplane.io/provider: crossplane_provider
```

#### Options

See the [sample crossplane.d/conf.yaml][4] for all available configuration options. By default, the check excludes the Go runtime (`collect_go_runtime_metrics`) and process (`collect_process_metrics`) metrics because of their high series count, and collects Kubernetes API client, webhook, and certificate watcher metrics (`collect_kubernetes_client_metrics`).

#### Log collection

The Datadog Agent can collect Crossplane logs from the Crossplane core and RBAC manager pods (container `crossplane`) and from provider pods (container `package-runtime`) through Kubernetes. Log collection is off by default. To enable it, see [Kubernetes Log Collection][12].

Add a logs annotation next to the check annotation from [Metric collection](#metric-collection). In the Crossplane Helm chart's `customAnnotations` value:

```yaml
customAnnotations:
  ad.datadoghq.com/crossplane.logs: '[{"source": "crossplane", "service": "<SERVICE_NAME>"}]'
```

In the provider `DeploymentRuntimeConfig`:

```yaml
spec:
  deploymentTemplate:
    spec:
      selector: {}
      template:
        metadata:
          annotations:
            ad.datadoghq.com/package-runtime.logs: '[{"source": "crossplane", "service": "<SERVICE_NAME>"}]'
```

### Validation

[Run the Agent's status subcommand][5] and look for `crossplane` under the Checks section.

## Data collected

### Metrics

See [metadata.csv][6] for a list of metrics provided by this integration.

### Events

The Crossplane integration does not submit events itself. The Datadog Cluster Agent collects Kubernetes events that Crossplane records on managed resources, such as `CannotConnectToProvider`, through [Kubernetes event collection][11], which is enabled by default.

### Service checks

See [service_checks.json][8] for a list of service checks provided by this integration.

## Troubleshooting

Need help? Contact [Datadog support][7].


[1]: https://www.crossplane.io/
[2]: https://app.datadoghq.com/account/settings/agent/latest
[3]: https://docs.datadoghq.com/containers/kubernetes/integrations/
[4]: https://github.com/DataDog/integrations-core/blob/master/crossplane/datadog_checks/crossplane/data/conf.yaml.example
[5]: https://docs.datadoghq.com/agent/configuration/agent-commands/#agent-status-and-information
[6]: https://github.com/DataDog/integrations-core/blob/master/crossplane/metadata.csv
[7]: https://docs.datadoghq.com/help/
[8]: https://github.com/DataDog/integrations-core/blob/master/crossplane/assets/service_checks.json
[9]: https://docs.crossplane.io/latest/guides/metrics/
[10]: https://docs.datadoghq.com/containers/kubernetes/tag/
[11]: https://docs.datadoghq.com/containers/kubernetes/configuration/#enable-kubernetes-event-collection
[12]: https://docs.datadoghq.com/agent/kubernetes/log/
