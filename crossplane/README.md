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

Crossplane runs on Kubernetes, so the check is usually configured with [Autodiscovery integration templates][3] on the Crossplane core pod and on each provider pod.

### Installation

The Crossplane check is included in the [Datadog Agent][2] package.
No additional installation is needed on your server.

### Configuration

#### Expose the metrics endpoints

The Crossplane core pod only exposes its metrics port when the Helm chart is installed with `metrics.enabled=true`:

```shell
helm upgrade --install crossplane crossplane --repo https://charts.crossplane.io/stable \
  --namespace crossplane-system --create-namespace --set metrics.enabled=true
```

Provider pods expose their metrics on port 8080 by default.

#### Crossplane core

Add the Autodiscovery annotations to the core pod through the chart's `customAnnotations` value, for example in a values file:

```yaml
metrics:
  enabled: true
customAnnotations:
  ad.datadoghq.com/crossplane.checks: |
    {
      "crossplane": {
        "init_config": {},
        "instances": [{"openmetrics_endpoint": "http://%%host%%:8080/metrics"}]
      }
    }
```

#### Providers

The package manager creates provider pods, so annotate them with a `DeploymentRuntimeConfig` and reference it from the `Provider`:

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
---
apiVersion: pkg.crossplane.io/v1
kind: Provider
metadata:
  name: provider-aws-s3
spec:
  package: xpkg.crossplane.io/crossplane-contrib/provider-aws-s3:v2.10.0
  runtimeConfigRef:
    name: datadog
```

Every provider exposes the same metric names, so tag each provider pod's metrics with its name to tell providers apart. Crossplane labels provider pods with `pkg.crossplane.io/provider`. Map that label to the `crossplane_provider` tag, for example in the Datadog Helm chart:

```yaml
datadog:
  podLabelsAsTags:
    pkg.crossplane.io/provider: crossplane_provider
```

With the Datadog Operator, set the same mapping in `spec.global.podLabelsAsTags`. Otherwise, set `DD_KUBERNETES_POD_LABELS_AS_TAGS='{"pkg.crossplane.io/provider":"crossplane_provider"}'` on the Agent.

#### Options

See the [sample crossplane.d/conf.yaml][4] for all available configuration options. By default, the check excludes the Go runtime (`collect_go_runtime_metrics`) and process (`collect_process_metrics`) metrics because of their high series count, while Kubernetes API client, webhook, and certificate watcher metrics (`collect_kubernetes_client_metrics`) are collected by default.

For an Agent running on a host, configure an `openmetrics_endpoint` for each Crossplane endpoint in the `crossplane.d/conf.yaml` file, in the `conf.d/` folder at the root of your Agent's configuration directory, then [restart the Agent][5].

The check splits the `gvk` label of the managed resource metrics, such as `s3.aws.upbound.io/v1beta1, Kind=Bucket`, into an `api_version` tag and a `kind` tag.

### Validation

[Run the Agent's status subcommand][6] and look for `crossplane` under the Checks section.

## Data collected

### Metrics

See [metadata.csv][7] for a list of metrics provided by this integration.

### Events

The Crossplane integration does not include any events.

### Service checks

See [service_checks.json][9] for a list of service checks provided by this integration.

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
[9]: https://github.com/DataDog/integrations-core/blob/master/crossplane/assets/service_checks.json
