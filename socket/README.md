# Socket

## Overview

[Socket][1] protects the software supply chain. It scans the open source dependencies of your repositories for malware, typosquats, vulnerabilities, and risky behavior, and checks new dependencies in pull requests.

This integration collects the following from a Socket organization:

- **Audit log**: administrative activity in Socket, such as sign-ins, member and role changes, API tokens, security policy and alert triage changes, webhooks and integrations, and repository and scan deletions. The audit log requires the Socket Enterprise plan.
- **Organization alerts**: alerts opened, updated, and cleared on your repositories' default branches, sent by a Socket webhook.
- **Pull request scans**: dependency findings on each pull request push, sent by a Socket webhook when the Socket GitHub App is installed.

With the out-of-the-box log pipeline, the logs are parsed, enriched, and mapped to the Open Cybersecurity Schema Framework (OCSF) for searching and analysis. The integration includes a dashboard covering supply chain alerts, pull request scans, and audit activity.

## Setup

### Generate an API token in Socket

1. Log in to the [Socket dashboard][2] as an organization owner or admin.
2. Go to **Settings** > **API Tokens**, and create a token with the `audit-log:list` scope.
3. Copy the API token.

### Connect your Socket organization to Datadog

1. In Datadog, open the [Socket integration tile][6], go to the **Configure** tab, and add your Socket organization name and API token.

    | Socket Parameters | Description                                                                   |
    |-------------------|-------------------------------------------------------------------------------|
    | Organization Name | The name of the Socket organization, as in `socket.dev/dashboard/org/<name>`. |
    | API Token         | The API token from [Generate an API token in Socket](#generate-an-api-token-in-socket).                                   |

2. Click **Save**.

### Send Socket alerts to Datadog

Socket sends alert changes by webhook as it produces them. Create one webhook in Socket for alerts. It can also carry pull request scans.

Webhooks require a Socket [Business or Enterprise plan][7]. The audit log is available only on the Enterprise plan. If you have the Business plan, skip [Generate an API token in Socket](#generate-an-api-token-in-socket) and [Connect your Socket organization to Datadog](#connect-your-socket-organization-to-datadog), and configure only the webhook.

1. In Datadog, create an [API key][3] for the webhook.
2. In the Socket dashboard, go to **Settings** > **Webhooks** and create a webhook with the following values:

    | Webhook field | Value                                                                                                                         |
    |---------------|-------------------------------------------------------------------------------------------------------------------------------|
    | Name          | `datadog`                                                                                                                     |
    | URL           | `https://http-intake.logs.<DATADOG_SITE>/api/v2/logs?ddsource=socket`                                                         |
    | Events        | `alert:created`, `alert:updated`, and `alert:cleared`. Optionally also `pull-request:scan`                                    |
    | Headers       | `DD-API-KEY`, set to the API key created in step 1 (under **Advanced settings**)                                              |
    | Signing key   | Click **Generate**, or use `whsec_` followed by base64 characters without `=` padding                                         |

    Replace `<DATADOG_SITE>` with your [Datadog site][4], such as `datadoghq.com` or `datadoghq.eu`.

    Socket sends `pull-request:scan` only for repositories connected through the Socket GitHub App.

Datadog receives alert changes from the time the webhook is created. An alert that was already open at that time appears when it is next updated or cleared.

## Data Collected

### Logs

This integration collects and forwards the following logs to Datadog under `source:socket`. The log pipeline names each record's stream in `@evt.category`:

| `@evt.category` | Contents                                        | Collection |
|-----------------|-------------------------------------------------|------------|
| `audit`         | The Socket audit log                            | API        |
| `alerts`        | Organization alerts opened, updated and cleared | Webhook    |
| `pull-request`  | Pull request scans                              | Webhook    |

### Metrics

The Socket integration does not include any metrics.

### Events

The Socket integration does not include any events.

### Service Checks

The Socket integration does not include any service checks.

## Support

For further assistance, contact [Datadog Support][5].

[1]: https://socket.dev/
[2]: https://socket.dev/dashboard
[3]: https://app.datadoghq.com/organization-settings/api-keys
[4]: https://docs.datadoghq.com/getting_started/site/
[5]: https://docs.datadoghq.com/help/
[6]: /integrations/socket
[7]: https://docs.socket.dev/docs/webhooks
