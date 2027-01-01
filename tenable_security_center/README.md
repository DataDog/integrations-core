# Agent Check: Tenable Security Center

## Overview

This check collects active, passive, compliance, and mitigated findings from an on-premises Tenable Security Center instance. Findings are submitted as generic resources for downstream security processing, with collection-health metrics and a connection service check.

## Setup

### Installation

The Tenable Security Center check is included in the Datadog Agent package. No additional installation is needed.

### Configuration

Edit `tenable_security_center.d/conf.yaml` in the Agent configuration directory. Configure the Security Center URL and an API access/secret key pair. For a private or self-signed CA, set `tls_ca_cert` to the CA bundle path. See the [sample configuration][1] for all available options.

### Validation

Run the Agent's `status` command and look for `tenable_security_center` under Checks.

## Data collected

### Metrics

See [metadata.csv][2] for the metrics provided by this integration.

### Events

The integration submits Tenable findings through the generic-resources event-platform track.

### Service checks

See [service_checks.json][3] for the service checks provided by this integration.

## Support

For support, contact [Datadog support][4].

[1]: https://github.com/DataDog/integrations-core/blob/master/tenable_security_center/datadog_checks/tenable_security_center/data/conf.yaml.example
[2]: https://github.com/DataDog/integrations-core/blob/master/tenable_security_center/metadata.csv
[3]: https://github.com/DataDog/integrations-core/blob/master/tenable_security_center/assets/service_checks.json
[4]: https://docs.datadoghq.com/help/
