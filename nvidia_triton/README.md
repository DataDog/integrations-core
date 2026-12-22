# Agent Check: Nvidia Triton

## Overview

This check monitors [Nvidia Triton][1] through the Datadog Agent.

**Minimum Agent version:** 7.50.0

**Note**: The metrics added in version 4.0.0 of this integration, such as the time to first response, model load duration, pinned memory, and TensorRT-LLM backend (`nvidia_triton.trt_llm.*`) metrics, require Agent v7.87.0 or later.

## Setup

Follow the instructions below to install and configure this check for an Agent running on a host. For containerized environments, see the [Autodiscovery Integration Templates][3] for guidance on applying these instructions.

### Installation

The Nvidia Triton check is included in the [Datadog Agent][2] package.
No additional installation is needed on your server.

#### OpenMetrics endpoint

By default, the Nvidia Triton server exposes all metrics through the Prometheus endpoint.
To enable all metrics reportings:

```
tritonserver --allow-metrics=true
```

To change the metric endpoint, use the `--metrics-address` option.

Example:

```
tritonserver --metrics-address=http://0.0.0.0:8002
```

In this case, the OpenMetrics endpoint is exposed at this URL: `http://<NVIDIA_TRITON_ADDRESS>:8002/metrics`.

The [latency summary][10] metrics are disabled by default. To enable summary metrics for latencies, use the command below:

```
tritonserver --metrics-config summary_latencies=true
```

The [latency histogram][15] metrics are disabled by default. To enable the request, queue, and compute and first response histograms, use the command below:

```
tritonserver --metrics-config summary_latencies=simplified --metrics-config histogram_latencies=true
```

When Triton serves models with the TensorRT-LLM backend, the integration also collects the [TensorRT-LLM metrics][16] (`nvidia_triton.trt_llm.*`).

The [response cache metrics][11] are not reported by default. You need to enable a cache implementation on the server side by specifying a <cache_implementation> and corresponding configuration.

For instance:

```
tritonserver --cache-config local,size=1048576
```

Nvidia Triton also offers the possibility to expose [custom metrics][12] through their Openemtrics endpoint. Datadog can also collect these custom metrics using the `extra_metrics` option.
<div class="alert alert-warning">These custom Nvidia Triton metrics are considered standard metrics in Datadog.</div>

### Configuration

1. Edit the `nvidia_triton.d/conf.yaml` file, in the `conf.d/` folder at the root of your Agent's configuration directory to start collecting your nvidia_triton performance data. See the [sample nvidia_triton.d/conf.yaml][4] for all available configuration options.

2. [Restart the Agent][5].

### Validation

[Run the Agent's status subcommand][6] and look for `nvidia_triton` under the Checks section.

## Data Collected

### Metrics

See [metadata.csv][7] for a list of metrics provided by this integration.

#### Model role tag

With [ensembles][17] or [Business Logic Scripting (BLS)][18], one client request increments the per-model metrics of every model it runs through. To tell client-facing models from the models they call, the integration tags every metric that has a `model` tag with `triton_model_role`:

- Internal: `triton_model_role:internal` means the model is a step of an ensemble, or a model called by a TensorRT-LLM `tensorrt_llm_bls` model, such as `preprocessing`, `tensorrt_llm`, and `postprocessing`.
- Entry: `triton_model_role:entry` means any other loaded model, such as the ensemble or BLS model itself, or a model served directly.

The integration reads the topology from the Triton HTTP API on `server_port`, through the `POST /v2/repository/index` and `GET /v2/models/<MODEL_NAME>/config` endpoints. Model configurations are fetched again when a model's loaded version changes, or at least every 10 minutes, since Triton can reload a configuration without changing the model version. If a request fails or returns an unexpected response, the integration keeps the last known roles and retries after 10 minutes. Until the topology is first retrieved, metrics have no `triton_model_role` tag. To disable the tag, set `collect_model_topology` to `false`.

If the server restricts these endpoints with `--http-restricted-api=model-repository,model-config:<KEY>=<VALUE>`, set the required header with the `headers` option:

```yaml
instances:
  - openmetrics_endpoint: http://localhost:8002/metrics
    headers:
      <KEY>: <VALUE>
```

If the endpoints cannot be reached, metrics are submitted without the `triton_model_role` tag, and the integration retries after 10 minutes.

### Events

The Nvidia Triton integration does not include any events.

### Service Checks

The Nvidia Triton integration includes two service checks.

See [service_checks.json][8] for a list of service checks provided by this integration.

### Logs

The Nvidia Triton integration can collect logs from the Nvidia Triton server and forward them to Datadog.

<!-- xxx tabs xxx -->
<!-- xxx tab "Host" xxx -->

1. Collecting logs is disabled by default in the Datadog Agent. Enable it in your `datadog.yaml` file:

   ```yaml
   logs_enabled: true
   ```

2. Uncomment and edit the logs configuration block in your `nvidia_triton.d/conf.yaml` file. Here's an example:

   ```yaml
   logs:
     - type: docker
       source: nvidia_triton
       service: nvidia_triton
   ```

<!-- xxz tab xxx -->
<!-- xxx tab "Kubernetes" xxx -->

Collecting logs is disabled by default in the Datadog Agent. To enable it, see [Kubernetes Log Collection][13].

Then, set Log Integrations as pod annotations. This can also be configured with a file, a configmap, or a key-value store. For more information, see the configuration section of [Kubernetes Log Collection][14].

**Annotations v1/v2**

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: nvidia_triton
  annotations:
    ad.datadoghq.com/apache.logs: '[{"source":"nvidia_triton","service":"nvidia_triton"}]'
spec:
  containers:
    - name: ray
```

<!-- xxz tab xxx -->
<!-- xxz tabs xxx -->


## Troubleshooting

Need help? Contact [Datadog support][9].


[1]: https://www.nvidia.com/en-us/ai-data-science/products/triton-inference-server/
[2]: /account/settings/agent/latest
[3]: https://docs.datadoghq.com/agent/kubernetes/integrations/
[4]: https://github.com/DataDog/integrations-core/blob/master/nvidia_triton/datadog_checks/nvidia_triton/data/conf.yaml.example
[5]: https://docs.datadoghq.com/agent/guide/agent-commands/#start-stop-and-restart-the-agent
[6]: https://docs.datadoghq.com/agent/guide/agent-commands/#agent-status-and-information
[7]: https://github.com/DataDog/integrations-core/blob/master/nvidia_triton/metadata.csv
[8]: https://github.com/DataDog/integrations-core/blob/master/nvidia_triton/assets/service_checks.json
[9]: https://docs.datadoghq.com/help/
[10]: https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/metrics.html#summaries
[11]: https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/metrics.html#response-cache-metrics
[12]: https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/metrics.html#custom-metrics
[13]: https://docs.datadoghq.com/agent/kubernetes/log/#setup
[14]: https://docs.datadoghq.com/agent/kubernetes/log/#configuration
[15]: https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/metrics.html#histograms
[16]: https://github.com/triton-inference-server/tensorrtllm_backend#triton-metrics
[17]: https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/ensemble_models.html
[18]: https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/bls.html
