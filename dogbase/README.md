# Agent Check: Dogbase

## Overview

This check monitors [Dogbase][1], Datadog's managed analytical database, through the Datadog Agent over the ClickHouse HTTP wire protocol.

Enable [Database Monitoring][9] (DBM) for deep visibility into query performance and database health, including query-level metrics, live and completed query snapshots, explain plans, query errors, schema metadata, and storage health metrics where supported by the target Dogbase deployment.

**Note**: Dogbase and Database Monitoring for Dogbase are in Private Preview. Because Dogbase runs Datadog's custom analytical engines while speaking SQL and the ClickHouse wire protocol, the check automatically discovers available `system.*` tables and degrades gracefully when ClickHouse-only tables are not present.

**Minimum Agent version:** 7.87.0

## Setup

Follow the instructions below to install and configure this check for an Agent running on a host. For containerized environments, see the [Autodiscovery Integration Templates][2] for guidance on applying these instructions.

### Installation

The Dogbase check is included in the [Datadog Agent][3] package. No additional installation is needed on your server.

### Configuration

#### Prepare Dogbase

Use a read-only user or scoped access token with permissions to query `system.*` metadata and query history tables on your Dogbase endpoint.

<!-- xxx tabs xxx -->
<!-- xxx tab "Host" xxx -->

#### Host

To configure this check for an Agent running on a host:

##### Metric collection

1. Edit the `dogbase.d/conf.yaml` file in the `conf.d/` folder at the root of your Agent's configuration directory. See the [sample dogbase.d/conf.yaml][4] for all available configuration options.

   *Note*: This integration uses `clickhouse-connect` over the ClickHouse HTTP wire protocol. For managed Dogbase endpoints over HTTPS, set `tls_verify: true`, configure the HTTPS port (such as `443` or `8443`), and supply either `username`/`password` or `access_token` (and optional `custom_headers`).

   *Note*: If your Dogbase deployment sits behind a single load-balanced endpoint and exposes cluster fan-out functions, set `single_endpoint_mode: true` so the Agent tags per-node series with `dogbase_node`.

2. [Restart the Agent][5].

##### Log collection

1. Collecting logs is disabled by default in the Datadog Agent. Enable it in your `datadog.yaml` file:

   ```yaml
   logs_enabled: true
   ```

2. Add the log files you want to collect to your `dogbase.d/conf.yaml` file:

   ```yaml
   logs:
     - type: file
       path: /var/log/dogbase/dogbase.log
       source: dogbase
       service: "<SERVICE_NAME>"
   ```

3. [Restart the Agent][5].

<!-- xxz tab xxx -->
<!-- xxx tab "Containerized" xxx -->

#### Containerized

For containerized environments, see the [Autodiscovery Integration Templates][2] for guidance on applying the parameters below.

##### Metric collection

| Parameter            | Value                                                                                              |
|----------------------|----------------------------------------------------------------------------------------------------|
| `<INTEGRATION_NAME>` | `dogbase`                                                                                          |
| `<INIT_CONFIG>`      | blank or `{}`                                                                                      |
| `<INSTANCE_CONFIG>`  | `{"server": "%%host%%", "port": "%%port%%", "username": "<USER>", "password": "<PASSWORD>"}`       |

##### Log collection

Collecting logs is disabled by default in the Datadog Agent. To enable it, see [Kubernetes log collection][6].

| Parameter      | Value                                               |
|----------------|-----------------------------------------------------|
| `<LOG_CONFIG>` | `{"source": "dogbase", "service": "<SERVICE_NAME>"}` |

<!-- xxz tab xxx -->
<!-- xxz tabs xxx -->

### Validation

[Run the Agent's status subcommand][7] and look for `dogbase` under the **Checks** section. Verify that `dogbase.can_connect` reports `1` and that metrics and DBM telemetry appear on the Dogbase Overview dashboard.

## Data Collected

### Metrics

See [metadata.csv][8] for a list of metrics provided by this integration.

### Events

The Dogbase check does not include any events.

### Service Checks

The Dogbase check does not include any service checks. Use the `dogbase.can_connect` gauge metric to monitor connectivity.

## Support

Need help? Contact [Datadog support][10].

[1]: https://www.datadoghq.com/blog/introducing-dogbase/
[2]: https://docs.datadoghq.com/agent/kubernetes/integrations/
[3]: https://app.datadoghq.com/account/settings/agent/latest
[4]: https://github.com/DataDog/integrations-core/blob/master/dogbase/datadog_checks/dogbase/data/conf.yaml.example
[5]: https://docs.datadoghq.com/agent/guide/agent-commands/#start-stop-and-restart-the-agent
[6]: https://docs.datadoghq.com/agent/kubernetes/log/
[7]: https://docs.datadoghq.com/agent/guide/agent-commands/#agent-status-and-information
[8]: https://github.com/DataDog/integrations-core/blob/master/dogbase/metadata.csv
[9]: https://docs.datadoghq.com/database_monitoring/
[10]: https://docs.datadoghq.com/help/
