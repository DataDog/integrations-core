# Agent Check: Ubiquiti UniFi

## Overview

This check monitors [Ubiquiti UniFi][1] network deployments through the Datadog Agent using a single local API key (`X-API-Key`) over your LAN, with no dependency on the UniFi cloud or local username/password session logins.

It queries both the official UniFi Network Integration API (`/integration/v1`) and the local `/api/s/{siteRef}/stat/device` and `/api/s/{siteRef}/stat/health` endpoints using the same `X-API-Key`. If a console does not allow `X-API-Key` access to `/stat/*`, the check automatically falls back to the Official Integration API and re-probes when the console's `applicationVersion` changes.

### What this integration monitors

- **Console connectivity and version**: Verifies reachability of the local UniFi OS console or self-hosted Network Application and reports the application version.
- **Consistent cross-device health and hardware**: Collects reachability, state, uptime, CPU and memory utilization, 1/5/15-minute load averages, heartbeat age, uplink RX/TX rates, firmware update availability, sensor temperatures, fan levels, hardware thermal status, console and gateway storage volume capacity, used bytes, and utilization per mount point (`ubiquiti_unifi.device.storage.size`, `ubiquiti_unifi.device.storage.used`, `ubiquiti_unifi.device.storage.utilization`), and console-wide pending-adoption device count across every gateway, switch, and access point.
- **Physical ports, AP uplinks, and PoE**: Reports operational and administrative status, negotiated and maximum speed, RX/TX bandwidth rates and utilization, byte/packet/error/drop counters, per-port PoE delivery status and power draw in watts, and switch-level PoE power budget, total drawn power, and utilization (`ubiquiti_unifi.device.poe.max_power`, `ubiquiti_unifi.device.poe.used_power`, `ubiquiti_unifi.device.poe.utilization`).
- **Access point radios**: Tracks active channel, channel width, transmit retries, transmit power, user and guest client counts, channel utilization (total, self-RX, self-TX, and estimated interference), and Wi-Fi satisfaction per frequency band (2.4 GHz, 5 GHz, 6 GHz).
- **WAN, VPN, connected clients, and site subsystems**: Collects WAN link status, latency, availability, per-target WAN uptime-monitor availability and latency (`ubiquiti_unifi.wan.monitor.availability`, `ubiquiti_unifi.wan.monitor.latency`), RX/TX throughput, speedtest results and completion status (`ubiquiti_unifi.wan.speedtest.status`), remote user VPN session counts and byte totals, aggregated connected client counts grouped by uplink device, client type, radio band, SSID, and network (`ubiquiti_unifi.client.count`, always emitted), optional per-client connectivity and connection duration (`ubiquiti_unifi.client.connected`, `ubiquiti_unifi.client.connection_duration`) plus enriched client wireless quality, experience satisfaction, wired/wireless throughput, and roaming metrics from `/stat/sta` when both `collect_client_metrics` and `collect_stat_metrics` are enabled (per-client volume scales with connected client count, so `collect_client_metrics` is disabled by default), site subsystem health and throughput, and site inventory counts (devices, clients, WANs, networks, Wi-Fi broadcasts, and site-to-site VPN tunnels).
- **Network Device Monitoring (NDM)**: Emits rich device metadata tags (including console-defined custom device tags as `unifi_device_tag:<name>`), enriched switch/gateway and access point interfaces (physical Ethernet uplinks and wireless radios), and port-to-port LLDP topology links so UniFi deployments appear cleanly in Datadog NDM. Topology links are built from UniFi uplink relationships between adopted devices, so sites without a UniFi gateway appear as an isolated island on the NDM topology map unless intermediate or upstream third-party devices are also monitored separately.

## Setup

Follow the instructions below to install and configure this check for an Agent running on a host. For containerized environments, see the [Autodiscovery Integration Templates][3] for guidance on applying these instructions.

### Installation

The Ubiquiti UniFi check is included in the [Datadog Agent][2] package.
No additional installation is needed on your server.

### Configuration

1. Generate a local Integration API key in your UniFi Network UI:
   - Open your local UniFi console and navigate to **Settings > Control Plane > Integrations**.
   - Create a new API key and copy its value. UniFi API keys inherit the permissions of the user who creates them; a dedicated local **View Only** (read-only) admin is recommended for official `/integration/v1` endpoints and `/device-tags`, and if `/stat/*` returns HTTP 401 or 403 under a restricted role, the check automatically falls back to `/integration/v1`.

2. Configure TLS for your local UniFi console:
   - UniFi OS consoles serve HTTPS with a self-signed certificate by default, and `tls_verify` defaults to `true`.
   - With `tls_verify: true`, the configured `host` must match a Subject Alternative Name (SAN) on the console certificate. Default UniFi OS self-signed certificates typically list `unifi.local`, `localhost`, and loopback addresses rather than the console's LAN IP, so resolve `unifi.local` via local DNS or `/etc/hosts`, or install a LAN CA-signed certificate covering your console's hostname or IP.
   - Export the console's PEM certificate (or provide your LAN CA bundle) and point `tls_ca_cert` to it:

     ```shell
     openssl s_client -showcerts -servername <CONSOLE_HOST> -connect <CONSOLE_HOST>:443 </dev/null 2>/dev/null \
       | openssl x509 -outform PEM > /etc/datadog-agent/certs/unifi-console.pem
     ```

   - As an optional fallback on a trusted private LAN, you can set `tls_verify: false`.

3. Edit the `ubiquiti_unifi.d/conf.yaml` file in the `conf.d/` folder at the root of your Agent configuration directory to start collecting UniFi metrics and NDM metadata. See the [sample ubiquiti_unifi.d/conf.yaml][4] for all available configuration options.

   Example configuration for a UniFi OS console (UDM Pro, UCG, Cloud Key, and similar):

   ```yaml
   init_config:

   instances:
     - host: unifi.local
       api_key: <YOUR_UNIFI_API_KEY>
       tls_ca_cert: /etc/datadog-agent/certs/unifi-console.pem
       namespace: default
       min_collection_interval: 60
       # Enabled by default; falls back automatically to /integration/v1 if rejected (HTTP 401/403/404).
       collect_stat_metrics: true
   ```

   For a self-hosted UniFi Network Application (non-UniFi OS), set `port: 8443` and `base_path: ""`. To restrict collection strictly to the official `/integration/v1` endpoints, set `collect_stat_metrics: false`.

4. [Restart the Agent][5].

### Log collection

The Ubiquiti UniFi log pipeline supports both CEF syslog forwarded through the Datadog Agent and structured JSON webhooks sent directly from UniFi Alarm Manager.

#### CEF Syslog

UniFi OS consoles can forward firewall, IDS/IPS, and system logs in Common Event Format (CEF) over syslog to the Datadog Agent:

1. In the UniFi Network UI, open **Settings > CyberSecure > Traffic Logging** (or **Settings > System > Integrations** on earlier releases) and enable **SIEM Server** / **Syslog** forwarding using **CEF** format pointed at your Datadog Agent host and UDP/TCP port (for example, `5140`).
2. Enable log collection in `datadog.yaml` (`logs_enabled: true`).
3. Add a `logs` section in `ubiquiti_unifi.d/conf.yaml`:

   ```yaml
   logs:
     - type: udp
       port: 5140
       service: ubiquiti_unifi
       source: ubiquiti_unifi
   ```

4. [Restart the Agent][5] and confirm logs arrive in Datadog Log Explorer under `source:ubiquiti_unifi`.

#### Alarm Manager webhooks

UniFi Alarm Manager can send structured JSON alarm events directly to Datadog Logs HTTP intake without requiring syslog forwarding:

1. In the UniFi Network UI, open **Alarm Manager** and create or edit an alarm rule.
2. Add a **Custom Webhook** action targeting the Datadog Logs intake URL for your [Datadog site][10] (optionally appending `ddtags` to match metric tags and dashboard template variables):

   ```text
   https://http-intake.logs.<DATADOG_SITE>/api/v2/logs?ddsource=ubiquiti_unifi&service=ubiquiti_unifi&ddtags=console_host:<CONSOLE_HOST>,site_name:<SITE_NAME>
   ```

   The optional `ddtags` parameter tags direct webhook logs with `console_host` and `site_name` (and optionally `host`) so they align with your integration metric tags and dashboard template variables. URL-encode tag values that contain spaces or reserved URL characters such as `&` or `,` (for example, `site_name:HQ%20Main`).

3. Configure the following custom HTTP headers on the webhook:
   - Header `DD-API-KEY`: `<DATADOG_API_KEY>`
   - Header `Content-Type`: `application/json`
4. Save the alarm rule and confirm events appear in Datadog Log Explorer under `source:ubiquiti_unifi` with `evt.name` populated; `device_id`, `device_ip`, and `ubiquiti_unifi.device_name` are also populated when the alarm payload includes device metadata (not all Alarm Manager webhook payloads include device MAC or IP). The UniFi log pipeline also tags CEF syslog and webhook logs with `device_id` and `device_name` for metric-to-log correlation when device metadata is present.

### NetFlow / IPFIX collection (Optional)

UniFi gateways that support NetFlow/IPFIX export can send flow telemetry directly to Datadog Agent Network Device Monitoring (NDM) NetFlow:

1. In the UniFi Network UI, navigate to **Settings > System > Integrations** (or **Traffic Identification / NetFlow**) and enable **NetFlow** / **IPFIX** export targeting your Datadog Agent IP and UDP port (for example, `2055` for NetFlow v5/v9 or `4739` for IPFIX).
2. Enable NetFlow collection in `datadog.yaml`:

   ```yaml
   network_devices:
     namespace: default
     netflow:
       enabled: true
       listeners:
         - flow_type: netflow9
           port: 2055
         - flow_type: ipfix
           port: 4739
   ```

3. [Restart the Agent][5] and view flow traffic in [Datadog NetFlow Monitoring][9].

### Monitoring a UniFi NVR (UNVR) over SNMP (Optional)

UniFi Network Video Recorders (UNVR) run UniFi Protect rather than the UniFi Network Application and are not exposed by the Network Integration API. You can monitor a UNVR alongside your UniFi network devices using Datadog's SNMP integration (based on Matt Fitzsimmons's UNVR SNMP setup guide).

This setup collects reachability, SNMP agent uptime (`sysUpTimeInstance`, which tracks `snmpd` start time rather than OS reboot), CPU utilization, load average, memory and swap utilization, disk I/O in blocks per second (where sustained writes reflect active Protect recording), and network interface throughput. UniFi UNVR SNMP does not expose per-drive SMART health, drive temperatures, RAID status, or recording volume capacity.

Because the UNVR reports the generic Linux/net-snmp `sysObjectID` (`1.3.6.1.4.1.8072.3.2.10`), Datadog's default Ubiquiti SNMP profile does not match automatically and you must configure `profile: unvr` explicitly.

1. Enable SNMPv3 on your UNVR in the UniFi OS console under **Settings > System > Advanced** using `authPriv` security with SHA authentication and AES privacy, then verify connectivity from your Datadog Agent host:

   ```shell
   snmpwalk -v3 -l authPriv -u <SNMP_USER> -a SHA -A <AUTH_PASSWORD> -x AES -X <PRIV_PASSWORD> <UNVR_IP> 1.3.6.1.2.1.1
   ```

2. Create a custom SNMP profile at `conf.d/snmp.d/profiles/unvr.yaml`:

   ```yaml
   extends:
     - _base.yaml
     - _generic-if.yaml

   metrics:
     - MIB: SNMPv2-MIB
       symbol:
         OID: 1.3.6.1.2.1.1.3.0
         name: sysUpTimeInstance
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.11.9.0
         name: ssCpuUser
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.11.10.0
         name: ssCpuSystem
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.11.11.0
         name: ssCpuIdle
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.11.5.0
         name: ssIOSent
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.11.6.0
         name: ssIOReceive
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.4.3.0
         name: memTotalSwap
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.4.4.0
         name: memAvailSwap
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.4.5.0
         name: memTotalReal
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.4.6.0
         name: memAvailReal
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.4.14.0
         name: memBuffer
     - MIB: UCD-SNMP-MIB
       symbol:
         OID: 1.3.6.1.4.1.2021.4.15.0
         name: memCached
     - MIB: UCD-SNMP-MIB
       table:
         OID: 1.3.6.1.4.1.2021.10
         name: laTable
       symbols:
         - OID: 1.3.6.1.4.1.2021.10.1.5
           name: laLoadInt
       metric_tags:
         - tag: load_period
           symbol:
             OID: 1.3.6.1.4.1.2021.10.1.2
             name: laNames
   ```

   Then add the UNVR instance to `conf.d/snmp.d/conf.yaml` with the `device_role:nvr` tag (use `device_role:nvr` consistently so the overview dashboard queries match):

   ```yaml
   instances:
     - ip_address: <UNVR_IP>
       snmp_version: 3
       user: <SNMP_USER>
       authProtocol: SHA
       authKey: <AUTH_PASSWORD>
       privProtocol: AES
       privKey: <PRIV_PASSWORD>
       profile: unvr
       tags:
         - device_role:nvr
   ```

3. Validate SNMP collection with `datadog-agent check snmp` and [restart the Agent][5]. Once metrics arrive, the optional **NVR - UniFi UNVR (Optional SNMP)** section at the bottom of the built-in Ubiquiti UniFi overview dashboard populates automatically.

4. Consider creating Datadog monitors for the following conditions:
   - **NVR unreachable**: Alert when `min:snmp.device.reachable{device_role:nvr}` drops below `1`.
   - **Recording stopped**: Alert on drops in `avg:snmp.ssIOSent{device_role:nvr}` using anomaly detection or a static threshold tuned to your camera count and baseline write rate.
   - **Memory pressure**: Alert when `(t - a - b - c) / clamp_min(t, 1) * 100` (computed from `snmp.memTotalReal`, `snmp.memAvailReal`, `snmp.memBuffer`, and `snmp.memCached` on `{device_role:nvr}`) exceeds `90%`.
   - **Swap growth**: Alert when `(t - a) / clamp_min(t, 1) * 100` (computed from `snmp.memTotalSwap` and `snmp.memAvailSwap` on `{device_role:nvr}`, guarded against divide-by-zero when `memTotalSwap` is `0`) exceeds `25%`.

### Validation

[Run the Agent's status subcommand][6] and look for `ubiquiti_unifi` under the Checks section.

## Data Collected

### Logs

The Ubiquiti UniFi log pipeline (`source:ubiquiti_unifi`) collects both CEF syslog logs forwarded through the Datadog Agent and structured JSON alarm webhooks sent from UniFi Alarm Manager. Collected logs cover firewall and IDS/IPS events, device and client connection and roaming transitions, WAN failover, and administrative or system activity, and correlate with Network Device Monitoring devices and metrics through `device_id` and `device_name` tags.

### Metrics

See [metadata.csv][7] for a list of metrics provided by this integration.

Note: The official UniFi Network Integration API v1 exposes configured site-to-site VPN tunnel inventory (`ubiquiti_unifi.site.vpn.tunnels`) and does not include a live per-tunnel operational status field.

Note: On `ubiquiti_unifi.client.*` metrics, the `device_id`, `device_name`, and `device_type` tags identify the connected uplink UniFi AP or switch, fall back to the site gateway for VPN and Teleport clients when no direct uplink device is reported, and are omitted when no uplink device can be resolved.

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
[9]: https://docs.datadoghq.com/network_monitoring/devices/netflow/
[10]: https://docs.datadoghq.com/getting_started/site/
