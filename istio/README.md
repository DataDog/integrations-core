# Istio check

## Overview

Datadog monitors every aspect of your Istio environment, so you can:
- Assess the health of Envoy and the Istio control plane with [logs](#log-collection).
- Break down the performance of your service mesh with [request, bandwidth, and resource consumption metrics](#metrics).
- Map network communication between containers, pods, and services over the mesh with [Cloud Network Monitoring][1].
- Drill into distributed traces for applications transacting over the mesh with [APM][2].
- Use [Datadog App and API Protection][30] to secure your Istio service mesh with real-time threat detection and blocking at the edge of your infrastructure. See this [Datadog blog post][32] to learn more about securing your APIs via Istio.

To learn more about monitoring your Istio environment with Datadog, [see the Monitor blog post][3].

**Minimum Agent version:** 6.1.0

## Setup

For general instructions on configuring integrations in containerized environments, see [Configure integrations with Autodiscovery on Kubernetes][4] or [Configure integrations with Autodiscovery on Docker][26].

This OpenMetrics-based integration has a _latest_ mode (`use_openmetrics: true`) and a _legacy_ mode (`use_openmetrics: false`). To get all the most up-to-date features, Datadog recommends enabling _latest_ mode. For more information, see [Latest and Legacy Versioning For OpenMetrics-based Integrations][25].

If you have multiple instances of Datadog collecting Istio metrics, make sure you are using the same mode for all of them. Otherwise, metrics data may fluctuate on the Datadog site.

Metrics marked as `[OpenMetrics V1]`, `[OpenMetrics V2]`, or `[OpenMetrics V1 and V2]` are only available using the corresponding mode of the Istio integration. Metrics marked as `Istio v1.5+` are collected using Istio version 1.5 or later.

### Installation (Metrics)

Istio is included in the Datadog Agent. [Install the Datadog Agent][5] on your Istio servers or in your cluster and point it at Istio.

#### Envoy

If you want to monitor the Envoy proxies in Istio, configure the [Envoy integration][6].

### Installation (Security - App and API Protection)

The installation process requires a different approach than enabling this integration. The installation instructions are available in the [Enabling App and API Protection for Istio][31] documentation.

### Configuration

#### Metric collection
To monitor Istio v1.5+ there are two key components matching the [Istio architecture][23] for the Prometheus-formatted metrics:

- **Data plane**: The `istio-proxy` sidecar containers
- **Control plane**: The `istiod` service managing the proxies

These are both run as `istio` Agent checks, but they have different responsibilities and are configured separately.

##### Data plane configuration

The default [`istio.d/auto_conf.yaml`][9] file automatically sets up monitoring for each of the `istio-proxy` sidecar containers. The Agent initializes this check for each sidecar container that it detects automatically. This configuration enables the reporting of `istio.mesh.*` metrics for the data exposed by each of these sidecar containers.

To customize the data plane portion of the integration, create a custom Istio configuration file `istio.yaml`. See [Configure integrations on Kubernetes][4] or [Configure integrations with Autodiscovery on Docker][26] for options in creating this file.

This file must contain:
```yaml
ad_identifiers:
  - proxyv2
  - proxyv2-rhel8

init_config:

instances:
  - use_openmetrics: true
    send_histograms_buckets: false
    istio_mesh_endpoint: http://%%host%%:15020/stats/prometheus
    tag_by_endpoint: false
```

Customize this file with any additional configurations. See the [sample istio.d/conf.yaml][8] for all available configuration options.

##### Kubernetes traffic metrics

The `kubernetes.traffic.*` metrics describe the requests and TCP connections that Istio proxies handle. They identify the client and server workloads and who caused each error. They are off by default and do not change the `istio.*` metrics.

To collect them, add these options to the instance in the custom `istio.yaml` file:

```yaml
    collect_kubernetes_traffic: true
    kubernetes_traffic_pod_name: "%%kube_pod_name%%"
    kubernetes_traffic_pod_uid: "%%kube_pod_uid%%"
```

- **Always filter by `reporter`.** The proxies of both ends can count the same request. Use `reporter:client` for what callers experience, and `reporter:server` to separate app errors from proxy errors.
- **Find who caused an error with `error_source` and `error_reason`.** By default, Istio does not tell whether a proxy or the app sent a 401 or 403, so these have `error_source:unknown`. To tell them apart, expose Envoy's `response_code_details` as a label of the `REQUEST_COUNT` metric with an [Istio `Telemetry` resource][34].
- **Use `reporter:client` for gRPC error rates.** Without `response_code_details`, the server's proxy reports a gRPC call that a policy denied as a success.
- **Check the number of series before a wide rollout.** It grows with the number of workload pairs and proxy pods. Each proxy is limited by `kubernetes_traffic_max_series`.

##### Control plane configuration
To monitor the Istio control plane and report the `mixer`, `galley`, `pilot`, and `citadel` metrics, configure the Agent to monitor the `istiod` deployment with one of the following Autodiscovery options:

<!-- xxx tabs xxx -->
<!-- xxx tab "Kubernetes annotations" xxx -->

```yaml
ad.datadoghq.com/discovery.checks: |
  {
    "istio": {
      "instances": [
        {
          "istiod_endpoint": "http://%%host%%:15014/metrics",
          "use_openmetrics": "true"
        }
      ]
    }
  }
```
<!-- xxz tab xxx -->
<!-- xxx tab "DatadogInstrumentation CRD" xxx -->

Target the `istiod` Deployment:

```yaml
apiVersion: datadoghq.com/v1alpha1
kind: DatadogInstrumentation
metadata:
  name: <CR_NAME>
  namespace: <WORKLOAD_NAMESPACE>
spec:
  targetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: istiod
  config:
    checks:
      - integration: istio
        containerName: discovery
        initConfig: {}
        instances:
          - istiod_endpoint: "http://%%host%%:15014/metrics"
            use_openmetrics: "true"
```

For setup details, see [Configure Autodiscovery with the DatadogInstrumentation CRD][33].

<!-- xxz tab xxx -->
<!-- xxz tabs xxx -->
**Note**: The Autodiscovery Annotations v2 syntax is supported for Agent v7.36+.

This annotation specifies the container `discovery` to match the default container name of the Istio container in this pod. Replace this annotation `ad.datadoghq.com/<CONTAINER_NAME>.checks` with the name (`.spec.containers[i].name`) of your Istio container if yours differs.

When using annotations, the method for applying them varies depending on the [Istio deployment strategy (Istioctl, Helm, Operator)][22] used. Consult the Istio documentation for the proper method. See the [sample istio.d/conf.yaml][8] for all available configuration options.

##### Ambient mode configuration

Istio ambient mode, generally available in Istio v1.24, replaces sidecar injection with two shared components: the `ztunnel` DaemonSet (L4 zero-trust tunneling) and optional `waypoint` proxies (L7 HTTP/gRPC processing). Set `istio_mode: ambient` and configure one or more of `ztunnel_endpoint`, `waypoint_endpoint`, and `istiod_endpoint` on the same instance. The check scrapes each endpoint that is set. Adjust the URLs in the example below to match your cluster's hostnames and ports.

Example static configuration in `istio.d/conf.yaml` covering all three components:

```yaml
init_config:

instances:
  - istio_mode: ambient
    use_openmetrics: true
    ztunnel_endpoint: http://ztunnel.istio-system.svc:15020/stats/prometheus
    waypoint_endpoint: http://waypoint.<NAMESPACE>.svc:15020/stats/prometheus
    istiod_endpoint: http://istiod.istio-system.svc:15014/metrics
```

Replace `<NAMESPACE>` with the namespace where you ran `istioctl waypoint apply`. Omit `waypoint_endpoint` if you have not deployed a waypoint proxy. The same options can be set via the Autodiscovery annotation syntax shown in the [Control plane configuration](#control-plane-configuration) section above.

#### Disable sidecar injection for Datadog Agent pods

If you are installing the [Datadog Agent in a container][10], Datadog recommends that you first disable Istio's sidecar injection.

_Istio versions >= 1.10:_

Add the `sidecar.istio.io/inject: "false"` **label** to the `datadog-agent` DaemonSet:

```yaml
# (...)
spec:
  template:
    metadata:
      labels:
        sidecar.istio.io/inject: "false"
    # (...)
```

This can also be done with the `kubectl patch` command.

```shell
kubectl patch daemonset datadog-agent -p '{"spec":{"template":{"metadata":{"labels":{"sidecar.istio.io/inject":"false"}}}}}'
```

_Istio versions <= 1.9:_

Add the `sidecar.istio.io/inject: "false"` **annotation** to the `datadog-agent` DaemonSet:

```yaml
# (...)
spec:
  template:
    metadata:
      annotations:
        sidecar.istio.io/inject: "false"
    # (...)
```

Using the `kubectl patch` command:

```shell
kubectl patch daemonset datadog-agent -p '{"spec":{"template":{"metadata":{"annotations":{"sidecar.istio.io/inject":"false"}}}}}'
```

#### Log collection

_Available for Agent versions >6.0_

First, enable the Datadog Agent to perform log collection in Kubernetes. See [Kubernetes Log Collection][13].

#### Istio logs

To collect Istio logs from your control plane (`istiod`), apply the following pod annotations for the deployment `istiod` in the `istio-system` namespace:

```yaml
ad.datadoghq.com/discovery.logs: |
  [
    {
      "source": "istio",
      "service": "<SERVICE_NAME>"
    }
  ]
```

This annotation specifies the container `discovery` to match the default container name of the Istio container in this pod. Replace this annotation `ad.datadoghq.com/<CONTAINER_NAME>.logs` with the name (`.spec.containers[i].name`) of your Istio container if yours differs.

Replace `<SERVICE_NAME>` with your desired Istio service name.

#### Envoy access logs

To collect Envoy access logs from your data plane (`istio-proxy`):

1. Enable [Envoy access logging within Istio][27]
2. Apply the following annotation to the pod where the `istio-proxy` container was injected

```yaml
ad.datadoghq.com/istio-proxy.logs: |
  [
    {
      "source": "envoy",
      "service": "<SERVICE_NAME>"
    }
  ]
```

This annotation specifies the container `istio-proxy` to match the default container name of the injected Istio sidecar container. Replace this annotation `ad.datadoghq.com/<CONTAINER_NAME>.logs` with the name (`.spec.containers[i].name`) of your Istio sidecar container if yours differs.

Replace `<SERVICE_NAME>` with your desired Istio proxy service name.

### Validation

[Run the Agent's `info` subcommand][14] and look for `istio` under the Checks section.

## Data Collected

### Metrics

See [metadata.csv][15] for a list of metrics provided by this check.

### Events

The Istio check does not include any events.

### Service Checks

See [service_checks.json][16] for a list of service checks provided by this integration.

## Troubleshooting

### Invalid chunk length error
If you see the following error on the legacy mode of the Istio integration (Istio integration version `3.13.0` or earlier):

```python
  Error: ("Connection broken: InvalidChunkLength(got length b'', 0 bytes read)",
  InvalidChunkLength(got length b'', 0 bytes read))
```

You can use the latest mode of the OpenMetrics-based Istio integration to resolve this error.

You must upgrade to at minimum Agent `7.31.0` and Python 3. See the [Configuration](#configuration) section to enable OpenMetrics.

### Using the generic OpenMetrics integration in an Istio deployment

If Istio proxy sidecar injection is enabled, monitoring other Prometheus metrics using the [OpenMetrics integration][20] with the same metrics endpoint as `istio_mesh_endpoint` can result in high custom metrics usage and duplicated metric collection.

To ensure that your OpenMetrics configuration does not redundantly collect metrics, either:

1. Use specific metric matching in the `metrics` configuration option, or
2. If using the wildcard `*` value for `metrics`, consider using the following OpenMetrics integration options to exclude metrics already supported by the Istio and Envoy integrations.

#### OpenMetrics latest mode configuration with generic metric collection

Be sure to exclude Istio and Envoy metrics from your configuration to avoid high custom metrics billing. Use `exclude_metrics` if `openmetrics_endpoint` is enabled.

```yaml
## Every instance is scheduled independent of the others.
#
instances:
  - openmetrics_endpoint: <OPENMETRICS_ENDPOINT>
    metrics:
    - '.*'
    exclude_metrics:
      - istio_.*
      - envoy_.*

```

#### OpenMetrics legacy mode configuration with generic metric collection

Be sure to exclude Istio and Envoy metrics from your configuration to avoid high custom metrics billing. Use `ignore_metrics` if `prometheus_url` is enabled.

```yaml
instances:
  - prometheus_url: <PROMETHEUS_URL>
    metrics:
      - '*'
    ignore_metrics:
      - istio_*
      - envoy_*
```

Need help? Contact [Datadog support][17].

## Further Reading

Additional helpful documentation, links, and articles:

- [Monitor your Istio service mesh with Datadog][18]
- [Learn how Datadog collects key metrics to monitor Istio][19]
- [How to monitor Istio with Datadog][3]

[1]: https://www.datadoghq.com/blog/monitor-istio-with-npm/
[2]: https://docs.datadoghq.com/tracing/setup_overview/proxy_setup/?tab=istio
[3]: https://www.datadoghq.com/blog/istio-datadog/
[4]: https://docs.datadoghq.com/containers/kubernetes/integrations/
[5]: /account/settings/agent/latest
[6]: https://github.com/DataDog/integrations-core/tree/master/envoy#istio
[7]: https://docs.datadoghq.com/agent/guide/agent-configuration-files/#agent-configuration-directory
[8]: https://github.com/DataDog/integrations-core/blob/master/istio/datadog_checks/istio/data/conf.yaml.example
[9]: https://github.com/DataDog/integrations-core/blob/master/istio/datadog_checks/istio/data/auto_conf.yaml
[10]: https://docs.datadoghq.com/agent/kubernetes/
[11]: https://docs.datadoghq.com/integrations/envoy/#log-collection
[12]: https://istio.io/v1.4/docs/tasks/observability/logs/collecting-logs/
[13]: https://docs.datadoghq.com/agent/kubernetes/log/
[14]: https://docs.datadoghq.com/agent/guide/agent-commands/#agent-status-and-information
[15]: https://github.com/DataDog/integrations-core/blob/master/istio/metadata.csv
[16]: https://github.com/DataDog/integrations-core/blob/master/istio/assets/service_checks.json
[17]: https://docs.datadoghq.com/help/
[18]: https://www.datadoghq.com/blog/monitor-istio-with-datadog
[19]: https://www.datadoghq.com/blog/istio-metrics/
[20]: https://docs.datadoghq.com/integrations/openmetrics/
[21]: https://github.com/DataDog/integrations-core/blob/7.32.x/istio/datadog_checks/istio/data/conf.yaml.example
[22]: https://istio.io/latest/docs/setup/install/
[23]: https://istio.io/latest/docs/ops/deployment/architecture/
[24]: https://docs.datadoghq.com/agent/kubernetes/integrations/?tab=file#configuration
[25]: https://docs.datadoghq.com/integrations/guide/versions-for-openmetrics-based-integrations
[26]: https://docs.datadoghq.com/containers/docker/integrations/
[27]: https://istio.io/latest/docs/tasks/observability/logs/access-log/
[30]: https://docs.datadoghq.com/security/application_security/?source=istio-tile-overview
[31]: https://docs.datadoghq.com/security/application_security/setup/istio/?source=istio-tile-setup
[32]: https://www.datadoghq.com/blog/app-api-protection-envoy-istio-nginx-haproxy/
[33]: https://docs.datadoghq.com/containers/guide/configure-autodiscovery-with-the-datadoginstrumentation-crd/
[34]: https://istio.io/latest/docs/tasks/observability/metrics/telemetry-api/
