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

   Replace the endpoint with the address reachable from the Agent. The example assumes the Agent can reach Kong at `localhost:8001`; containerized or remote deployments need their own reachable address. Do not expose an administrative endpoint publicly just to enable collection.

3. [Restart the Agent][3].

For containerized deployments, use an [Autodiscovery configuration][4] with integration name `kong` and an instance such as:

```json
{"openmetrics_endpoint": "http://%%host%%:8001/metrics"}
```

The OpenMetrics implementation requires Python 3. Existing legacy status-API configurations remain separate from this setup. See the [sample configuration][5] for available options and legacy configuration.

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
[2]: https://docs.konghq.com/hub/kong-inc/prometheus/
[3]: https://docs.datadoghq.com/agent/guide/agent-commands/#start-stop-and-restart-the-agent
[4]: https://docs.datadoghq.com/agent/kubernetes/integrations/
[5]: https://github.com/DataDog/integrations-core/blob/master/kong/datadog_checks/kong/data/conf.yaml.example
[6]: https://docs.datadoghq.com/agent/kubernetes/log/
[7]: https://docs.datadoghq.com/agent/guide/agent-commands/#agent-status-and-information
