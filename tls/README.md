# Agent Check: TLS

## Overview

This check monitors [TLS][1] protocol versions, certificate expiration and validity, etc.

**Notes**:

1. Only TCP is supported.
2. Only leaf / end user certificates are verified (not intermediate and root certificates).

**Minimum Agent version:** 6.12.0

## Setup

### Installation

The TLS check is included in the [Datadog Agent][2] package.
No additional installation is needed on your server.

### Configuration

<!-- xxx tabs xxx -->
<!-- xxx tab "Host" xxx -->

#### Host

To configure this check for an Agent running on a host:

1. Edit the `tls.d/conf.yaml` file, in the `conf.d/` folder at the root of your Agent's configuration directory to start collecting your TLS data. See the [sample tls.d/conf.yaml][3] for all available configuration options.

2. [Restart the Agent][4].

<!-- xxz tab xxx -->
<!-- xxx tab "Containerized" xxx -->

#### Containerized

For containerized environments, see the [Autodiscovery Integration Templates][5] for guidance on applying the parameters below.

| Parameter            | Value                                  |
| -------------------- | -------------------------------------- |
| `<INTEGRATION_NAME>` | `tls`                                  |
| `<INIT_CONFIG>`      | blank or `{}`                          |
| `<INSTANCE_CONFIG>`  | `{"server": "%%host%%", "port":"443"}` |

**Note**: If you are using internal certificates that are not from a well-known, trusted CA, certain metrics may not report to Datadog. Use `tls_verify: false` in your integration template to report all metrics in this instance.

<!-- xxz tab xxx -->
<!-- xxz tabs xxx -->

### Validation

[Run the Agent's status subcommand][6] and look for `tls` under the Checks section.

## Data Collected

### Metrics

See [metadata.csv][7] for a list of metrics provided by this integration.

### Events

TLS does not include any events.

### Service Checks

See [service_checks.json][8] for a list of service checks provided by this integration.

The `tls.cert_chain_algorithms` service check helps find endpoints whose certificate chains browsers reject or plan to reject. To disable it, set `check_chain_algorithms` to `false`.

The service check returns:

- `CRITICAL` when a certificate in the chain is signed with SHA-1 or an MD-family algorithm (MD2, MD4, or MD5), or has an RSA key under 2048 bits. A root's own self-signature isn't assessed, except for a self-signed certificate that a remote endpoint presents first.
- `WARNING` when a CA certificate in the chain has an ECDSA P-256 key. Chrome, Edge, Firefox, and Apple platforms reject these keys in public chains starting March 15, 2027.
- `UNKNOWN` when the chain can't be assessed: the remote handshake fails verification, no certificate is retrieved, the remote chain can't be retrieved, or a certificate in the chain can't be parsed.

The status message lists the first five problems.

How the check assesses the chain:

- When the handshake verifies the server, only the verified chain is assessed. Extra certificates that the server sends outside that path are ignored.
- The P-256 policy covers only public chains, so the P-256 check applies only to remote endpoints verified against the system trust store. It's skipped when `tls_ca_cert` is set, when `tls_verify` is `false`, and for `local_cert_path`. Roots added to the operating system trust store, for example by group policy, still count as public.
- In remote mode with verification on, OpenSSL usually rejects weak keys and digests during the handshake. In that case, this check returns `UNKNOWN` with OpenSSL's reason, and `tls.cert_validation` returns `CRITICAL`. A remote `CRITICAL` from this check appears when `tls_verify` is `false`.

## Troubleshooting

Need help? Contact [Datadog support][9].


[1]: https://en.wikipedia.org/wiki/Transport_Layer_Security
[2]: /account/settings/agent/latest
[3]: https://github.com/DataDog/integrations-core/blob/master/tls/datadog_checks/tls/data/conf.yaml.example
[4]: https://docs.datadoghq.com/agent/guide/agent-commands/#start-stop-and-restart-the-agent
[5]: https://docs.datadoghq.com/agent/kubernetes/integrations/
[6]: https://docs.datadoghq.com/agent/guide/agent-commands/#agent-status-and-information
[7]: https://github.com/DataDog/integrations-core/blob/master/tls/metadata.csv
[8]: https://github.com/DataDog/integrations-core/blob/master/tls/assets/service_checks.json
[9]: https://docs.datadoghq.com/help/
