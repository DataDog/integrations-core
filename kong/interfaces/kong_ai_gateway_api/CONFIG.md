### AI usage and costs

> This interface is a draft. Its credential form and raw-data dataflow are defined, but the new interface is not connected to the crawler runtime or ITS scheduling. Kong's Cloud Cost Management parser is also unfinished. Do not release this interface or treat saving an account as proof of collection or CCM availability.

The Konnect API crawler collects AI Gateway request counts, token usage, and Kong-estimated USD costs. It queries Konnect Analytics rather than scraping a gateway's Prometheus endpoint. No Datadog Agent or separately operated OpenTelemetry Collector is required for this API collection path.

#### Connection settings

The API interface's account form uses the crawler's existing setting names. Define one account per AI Gateway; the form alone does not start collection.

| Setting | Crawler field | Description |
| --- | --- | --- |
| Konnect API token | `kong_api_token` | A Konnect bearer token with permission to query the gateway's AI usage analytics. This is not an LLM provider API key. |
| Konnect region | `kong_region` | The region hosting the gateway: `us`, `eu`, `au`, `me`, `in`, or `sg`. |
| AI Gateway ID | `kong_ai_gateway_id` | The UUID of the AI Gateway to collect. Each crawler account selects one gateway. |

Only the US region has been live-tested for this crawler. Available analytics depend on the account's permissions and entitlements. Keep tokens in the integration's secure credential fields, not in task options or configuration examples.

When the interface is ready for approved testing:

1. Enter an account name.
2. Paste the Konnect token into **Konnect API token**.
3. Select the **Konnect region** that hosts the gateway.
4. Enter the gateway's UUID in **AI Gateway ID**.

The API interface defines one always-on raw resource dataflow, `kong-ai-gateway-api-query`. Here, always-on means that an enabled API account has no separate dataflow toggle; it does not define a crawl schedule, enable an account, or activate a live task. No CCM collection toggle is exposed by this draft.

#### Collection

The existing QUERY crawler posts read queries to the regional Konnect Analytics endpoint:

```text
https://<region>.api.konghq.com/v2/metrics
```

The crawler collects three metric batches for each of two separate breakdowns: model and Consumer. Each query also includes time.

- Request count, prompt tokens, and completion tokens.
- Total tokens, cached tokens, and estimated generation cost.
- Embedding tokens and estimated embedding cost.

The model and Consumer breakdowns represent overlapping views of the same activity. Do not add them together or infer a joint model-by-Consumer breakdown. Consumer values are not automatically human identities or email addresses. The relationship between generation and embedding cost must be established before a downstream parser adds them.

ITS controls invocation and the object-store destination. The crawler's default requested window is the previous 24 hours ending at the last whole UTC hour. That default is not a deployed schedule or a completeness guarantee. Konnect can adjust returned boundaries and use coarser buckets; actual response metadata must be retained.

#### Destination and availability

The intended flow is:

```text
Konnect Analytics API → QUERY crawler → ITS object store (S3) → CCM parser
```

Raw snapshots contain both usage and cost fields. They are not CCM cost records or Datadog metrics. Kong's values are estimated USD, not provider-invoiced charges. Analytics can arrive late or be revised; the crawler does not establish a settling deadline or accounting completeness.

Kong-specific ITS account/task wiring and the CCM consumer remain separate implementation steps. Saving this interface must not be described as enabling collection until those steps are implemented and validated. Agent Console consumption is not established by raw S3 delivery.

#### Release dependencies

The new API interface declares source-type ID `96333497` and dataflow `kong-ai-gateway-api-query` under the Kong app. The existing crawler still declares source-type ID `95035195`, dataflow `kong-ai-gateway-query`, and integration ID `kong-ai-gateway`. These are not yet aligned; the new interface must not be released as functional until runtime mapping, a compatible SDK version, and account/task lifecycle wiring are implemented and validated together.

The new dataflow is distinct because the standalone app already provides the old dataflow. Do not delete the standalone registration or move existing accounts/tasks as part of this draft. The final mapping from the Kong API interface to the crawler's integration ID must be verified before creating ITS templates. Public v2 account endpoints are not enabled by this account form.

For gateway operational metrics and optional access/error logs, use the separate **Gateway monitoring** Agent interface. Agent OTLP versus OpenMetrics for AI metrics is outside this API interface definition.
