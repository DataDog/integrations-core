# Agent Check: Ubiquiti UniFi

## Overview

This check monitors [Ubiquiti UniFi][1] network deployments through the Datadog Agent using the local UniFi Network Integration API (`/integration/v1`), with no dependency on the UniFi cloud.

### What this integration monitors

- **Console connectivity and version**: Verifies reachability of the local UniFi OS console or self-hosted Network Application and reports the application version.
- **Device health and inventory**: Collects reachability, state, uptime, CPU and memory utilization, 1/5/15-minute load averages, heartbeat age, uplink RX/TX rates, firmware update availability, and console-wide pending-adoption device count.
- **Physical ports and PoE**: Reports port operational status, negotiated speed, maximum supported speed, and Power over Ethernet (PoE) delivery state.
- **Access point radios**: Tracks active radio channel and transmit retry percentage per frequency band (2.4 GHz, 5 GHz, 6 GHz).
- **Site summaries and VPN tunnels**: Reports adopted device counts by state and type, connected client counts by connection type (`wired`, `wireless`, `vpn`, `teleport`), and configured site-to-site VPN tunnel counts by tunnel type.
- **Network Device Monitoring (NDM)**: Emits device, physical interface, and uplink topology link metadata so UniFi gateways, switches, and access points appear in Datadog NDM.

## Setup

Follow the instructions below to install and configure this check for an Agent running on a host. For containerized environments, see the [Autodiscovery Integration Templates][3] for guidance on applying these instructions.

### Installation

The Ubiquiti UniFi check is included in the [Datadog Agent][2] package.
No additional installation is needed on your server.

### Configuration

1. Generate a local Integration API key in your UniFi Network UI:
   - Open your local UniFi console and navigate to **Settings > Control Plane > Integrations**.
   - Create a new API key and copy its value.

2. Configure TLS for your local UniFi console:
   - UniFi OS consoles serve HTTPS with a self-signed certificate by default, and `tls_verify` defaults to `true`.
   - To verify the console certificate on a LAN, export the PEM certificate and point `tls_ca_cert` to it:

     ```shell
     openssl s_client -showcerts -connect <CONSOLE_IP>:443 </dev/null 2>/dev/null \
       | openssl x509 -outform PEM > /etc/datadog-agent/certs/unifi-console.pem
     ```

   - Alternatively, on a trusted private LAN, you can set `tls_verify: false` in your instance configuration.

3. Edit the `ubiquiti_unifi.d/conf.yaml` file in the `conf.d/` folder at the root of your Agent configuration directory to start collecting UniFi metrics and NDM metadata. See the [sample ubiquiti_unifi.d/conf.yaml][4] for all available configuration options.

   Example configuration for a UniFi OS console (UDM Pro, UCG, Cloud Key, and similar):

   ```yaml
   init_config:

   instances:
     - host: 192.0.2.1
       api_key: <YOUR_UNIFI_API_KEY>
       tls_ca_cert: /etc/datadog-agent/certs/unifi-console.pem
       namespace: default
   ```

   For a self-hosted UniFi Network Application (non-UniFi OS), set `port: 8443` and `base_path: ""`.

4. [Restart the Agent][5].

### Validation

[Run the Agent's status subcommand][6] and look for `ubiquiti_unifi` under the Checks section.

## Data Collected

### Metrics

See [metadata.csv][7] for a list of metrics provided by this integration.

Note: The official UniFi Network Integration API v1 exposes configured site-to-site VPN tunnel inventory (`ubiquiti_unifi.site.vpn.tunnels`) and does not include a live per-tunnel operational status field.

### Events

The Ubiquiti UniFi integration does not include any events.

### Service Checks

The Ubiquiti UniFi integration does not include any service checks. Use the `ubiquiti_unifi.can_connect` metric to monitor console reachability.

## Uninstallation

To disable the integration, rename the configuration file from `ubiquiti_unifi.d/conf.yaml` to `ubiquiti_unifi.d/conf.yaml.example`. Alternatively, if you are running a containerized environment, remove the annotation used to enable the integration.

## Support

Need help? Contact [Datadog support][8].

[1]: https://ui.com/
[2]: https://app.datadoghq.com/account/settings/agent/latest
[3]: https://docs.datadoghq.com/containers/kubernetes/integrations/
[4]: https://github.com/DataDog/integrations-core/blob/master/ubiquiti_unifi/datadog_checks/ubiquiti_unifi/data/conf.yaml.example
[5]: https://docs.datadoghq.com/agent/configuration/agent-commands/#start-stop-and-restart-the-agent
[6]: https://docs.datadoghq.com/agent/configuration/agent-commands/#agent-status-and-information
[7]: https://github.com/DataDog/integrations-core/blob/master/ubiquiti_unifi/metadata.csv
[8]: https://docs.datadoghq.com/help/
