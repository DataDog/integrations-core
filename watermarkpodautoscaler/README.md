# Agent Check: WatermarkPodAutoscaler

## Overview

This check monitors the [WatermarkPodAutoscaler][1] (WPA) controller and its `WatermarkPodAutoscaler` custom resources. The WPA controller scales Kubernetes workloads between a low and a high watermark of a metric.

The integration collects:
- Controller metrics from the WPA controller's OpenMetrics endpoint: the autoscaling value and watermarks, the proposed and effective replica counts, scaling conditions and the controller-runtime reconcile and workqueue metrics.
- Kubernetes signals for `WatermarkPodAutoscaler` resources, declared in [`assets/kubernetes/crds.yaml`][10]: resource manifests and indexed fields in the Kubernetes Explorer, custom resource metrics, and Kubernetes events.

## Setup

### Installation

The WatermarkPodAutoscaler check is included in the [Datadog Agent][2] package. No additional installation is needed.

### Configuration

The Agent discovers the WPA controller container (image `watermarkpodautoscaler`) through [Autodiscovery][3] and scrapes `http://%%host%%:8383/metrics`. No configuration is needed for the default controller deployment.

The WatermarkPodAutoscaler Helm chart sets its own Autodiscovery annotations on the controller pod, which run the generic `prometheus` check. Pod annotations take precedence over this integration's default configuration. To use this integration instead, remove those annotations.

To configure the check manually, see the [sample watermarkpodautoscaler.d/conf.yaml][4] for all available options, then [restart the Agent][5].

### Validation

[Run the Agent's status subcommand][6] and look for `watermarkpodautoscaler` under the Checks section.

## Data collected

### Metrics

See [metadata.csv][7] for a list of metrics provided by this integration.

### Events

The Cluster Agent collects the Kubernetes events that the WPA controller emits on `WatermarkPodAutoscaler` resources, such as `Scaling`, `FailedScale` and `FailedGetExternalMetric`.

### Service checks

The WatermarkPodAutoscaler integration does not include any service checks.

## Troubleshooting

Need help? Contact [Datadog support][9].


[1]: https://github.com/DataDog/watermarkpodautoscaler
[2]: https://app.datadoghq.com/account/settings/agent/latest
[3]: https://docs.datadoghq.com/containers/kubernetes/integrations/
[4]: https://github.com/DataDog/integrations-core/blob/master/watermarkpodautoscaler/datadog_checks/watermarkpodautoscaler/data/conf.yaml.example
[5]: https://docs.datadoghq.com/agent/configuration/agent-commands/#start-stop-and-restart-the-agent
[6]: https://docs.datadoghq.com/agent/configuration/agent-commands/#agent-status-and-information
[7]: https://github.com/DataDog/integrations-core/blob/master/watermarkpodautoscaler/metadata.csv
[9]: https://docs.datadoghq.com/help/
[10]: https://github.com/DataDog/integrations-core/blob/master/watermarkpodautoscaler/assets/kubernetes/crds.yaml
