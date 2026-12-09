### AI usage and costs

> This interface is a draft. Its credential form and raw-data dataflow are defined, but ITS scheduling and the downstream Cloud Cost Management and AI Console consumers are unfinished. Do not release this interface or treat saving an account as proof of collection or product availability.

The Konnect API crawler collects raw AI Gateway usage and cost events from Kong AI Cost Management. It does not scrape a gateway's Prometheus endpoint and does not require a Datadog Agent or separately operated OpenTelemetry Collector.

#### Connection settings

Define one account per AI Gateway. The form alone does not start collection.

| Setting | Crawler field | Description |
| --- | --- | --- |
| Konnect API token | `kong_api_token` | A Konnect bearer token with permission to list AI Cost Management usage events. This is not an LLM provider API key. |
| Konnect region | `kong_region` | The Konnect production region: `us`, `eu`, `au`, `me`, `in`, or `sg`. |
| AI Gateway ID | `kong_ai_gateway_id` | The control plane UUID represented by the event source `//control-planes/<uuid>`. Each crawler account selects one gateway. |

Only the US sandbox has been live-tested for this crawler. The sandbox token had organization-scoped list/query access and advertised a 2,000 requests/minute limit, but customer permissions, entitlements, and production quota scope still require confirmation. Keep tokens in secure credential fields, not task options or configuration examples.

When the interface is ready for approved testing:

1. Enter an account name.
2. Paste the Konnect token into **Konnect API token**.
3. Select the **Konnect region** that hosts the gateway.
4. Enter the gateway's control plane UUID in **AI Gateway ID**.

The API interface defines one always-on raw resource dataflow, `kong-ai-gateway-api-query`. Here, always-on means an enabled API account has no separate dataflow toggle; it does not define a schedule, enable an account, or create a live task.

#### Collection

The QUERY crawler reads the regional Cost Management endpoint:

```text
GET https://<region>.api.konghq.com/v1/ai-cost-management/events
```

Each invocation filters events by the configured control-plane source and a rolling event-time window, then follows Kong's relative pagination links. The current default rereads the previous 24 hours ending at the last whole UTC hour. That default is not a completeness guarantee because Kong has not provided a maximum late-arrival delay.

The crawler preserves each complete CloudEvent without flattening, joining, or repricing it. Events include stable source-scoped IDs, event time, optional subject identity, model/provider/client context, gateway provenance, token quantities, reported cost, and cache cost when supplied. Cost Management records successful requests only; failures, latency, traces, logs, MCP/A2A, and guardrail signals remain OTel concerns.

Kong retains usage events for 13 months. Redelivery of the same source, ID, and event time is last-write-wins; a changed ID or event time creates a new event. Rolling rereads intentionally redeliver revisions so downstream consumers can upsert by stable event identity.

#### Destination and availability

The intended flow is:

```text
Kong AI Cost Management API → QUERY crawler → ITS object storage → product consumers
```

Raw events are not CCM cost records or Datadog metrics. Separate consumers must implement stable-ID replay handling and normalize the same raw data for CCM and AI Console. No direct SDK metric or log submission occurs in this crawler.

Kong-specific ITS account/task lifecycle, recurring scheduling, S3 delivery proof, CCM normalization, and AI Console metrics remain separate implementation steps. Saving this interface must not be described as enabling collection until those steps are implemented and validated.

#### Release dependencies

This interface declares source-type ID `96333497` and dataflow `kong-ai-gateway-api-query` under the existing Kong app. The companion crawler-sdk PR proposes version 1.2.0 with the same identity and raw-event contract; Dogweb must publish/pin that artifact and explicitly preserve the secondary-source binding during automatic discovery.

Before release, validate customer Cost Management permission/entitlement, production quota scope, maximum late-arrival behavior, and that `kong_ai_gateway_id` is the control-plane UUID used in event `source`. The unshipped standalone app/source/dataflow (`kong-ai-gateway`, `95035195`, `kong-ai-gateway-query`) is retired only after the replacement path is accepted.

For gateway operational metrics and optional access/error logs, use the separate **Gateway monitoring** Agent interface. OTel remains a separate option for near-real-time AI latency, failures, traces, logs, MCP/A2A, and guardrail telemetry.
