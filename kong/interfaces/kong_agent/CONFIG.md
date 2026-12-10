### Gateway monitoring

Use the Datadog Agent to collect Kong Gateway traffic, latency, connections, runtime metrics, and health checks. Optionally collect gateway access and error logs.

This interface uses the existing Kong Agent check. It does not configure the Konnect API crawler, publish Cloud Cost Management records, or configure OpenTelemetry collection. AI token and cost metrics are not included in the check's default metric mapping.

#### Installation

The Kong check is included in the Datadog Agent package. Install the [Datadog Agent][1] on a host or in a container with network access to Kong's metrics endpoint.

#### Metric collection

1. Enable Kong's [Prometheus plugin][2] to expose metrics. The Datadog Agent periodically scrapes this endpoint; it does not call the Konnect Analytics API.
2. Add an instance to `kong.d/conf.yaml` in the Agent's configuration directory:

   ```yaml
   init_config:

   instances:
     - openmetrics_endpoint: http://localhost:8001/metrics
   ```

   For a self-managed gateway using the Admin API, replace `localhost:8001` with an address the Agent can reach. Keep the administrative endpoint private.

   For Konnect, use the data plane's [Status API `/metrics` endpoint][2]. The default listener is `127.0.0.1:8007`; when the Agent is not on the same host, configure [`status_listen`][8] on a private address the Agent can reach. Set `openmetrics_endpoint` to that listener's `/metrics` URL.

3. [Restart the Agent][3].

For containerized deployments, use an [Autodiscovery configuration][4] with integration name `kong`. The example below uses the Admin API. For Konnect, substitute the data plane's reachable Status API port, such as `8007` when using the default port.

```json
{"openmetrics_endpoint": "http://%%host%%:8001/metrics"}
```

The OpenMetrics implementation requires Python 3. See the [sample configuration][5] for available options and legacy configuration.

#### Optional log collection

Log collection is disabled by default. To collect file-based Kong access and error logs:

1. Enable logs in `datadog.yaml`:

   ```yaml
   logs_enabled: true
   ```

2. Add log sources to `kong.d/conf.yaml`:

   ```yaml
   logs:
     - type: file
       path: /var/log/nginx/access.log
       service: '<SERVICE>'
       source: kong

     - type: file
       path: /var/log/nginx/error.log
       service: '<SERVICE>'
       source: kong
   ```

   Replace the paths and service name for your deployment. These paths are examples; the Agent must be able to read the files.

3. Restart the Agent.

For containerized deployments, follow the [Kubernetes log collection instructions][6] and configure the log source as `kong` and the service as your service name.

#### Validation

Run the [Agent status command][7] and find `kong` under **Checks**. Confirm that Kong metrics, such as `kong.nginx.requests.total` when exposed by your Kong version, arrive in Datadog. The available metrics depend on your Kong version and plugin configuration.

To collect Konnect AI usage and estimated cost snapshots, use the separate **AI usage and costs** API interface. It does not require this Agent check.

[1]: https://docs.datadoghq.com/agent/
[2]: https://developer.konghq.com/plugins/prometheus/#accessing-the-metrics
[3]: https://docs.datadoghq.com/agent/guide/agent-commands/#start-stop-and-restart-the-agent
[4]: https://docs.datadoghq.com/agent/kubernetes/integrations/
[5]: https://github.com/DataDog/integrations-core/blob/master/kong/datadog_checks/kong/data/conf.yaml.example
[6]: https://docs.datadoghq.com/agent/kubernetes/log/
[7]: https://docs.datadoghq.com/agent/guide/agent-commands/#agent-status-and-information
[8]: https://developer.konghq.com/gateway/configuration/#status-listen
