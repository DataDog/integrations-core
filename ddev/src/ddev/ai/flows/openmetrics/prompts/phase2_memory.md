---
type: memory_prompt
name: phase2_memory
---
Summarize this phase for the **next phase, which writes the test suite**. The test author
does not see your work directly — this summary is their specification of what to test, so
be precise about **intent**, not just about what the code now contains. The goal is that
the tests validate the *intended* behavior of the check, rather than rubber-stamping
whatever the current implementation happens to do.

Keep it tight and factual. Include:

- The integration name and directory, and the **metric prefix** / `__NAMESPACE__`
  (exactly, no trailing dot).
- Every endpoint mapping file and how `check.py` links it. State whether convention loads the
  single `metrics.yaml` or a `METRICS_MAP` tuple loads multiple endpoint YAMLs.
- Every endpoint URL and fixture path the tests must mock, and whether the test environment
  exposes all endpoints in one service topology.
- **What the test environment is, where it lives, and what it declares.** Its type (Docker Compose
  or kind), the directory relative to the integration root, and the exact files that define it — it
  is not always `tests/docker/` and not always `docker-compose.yaml`, and the test author builds
  `conftest.py` from what you state here rather than from any convention.
  - Docker Compose: the service names, the ports the compose publishes and whether they are
    hardcoded or read from variables, and every environment variable it references.
  - kind: the Helm chart, its version or the variable that sets it, and its values; the namespace;
    the manifests to apply and their order; and for every endpoint the Service, namespace, and port
    that expose it, or that none does, with the workload's pod labels and container port; each
    endpoint's scheme and whether it needs a bearer token or client certificate, and any
    metrics-reader ServiceAccount or role the lab provides. Include
    the kind cluster config's node count and `extraPortMappings`, if any, and any locally built
    image.
- **Anything already under `tests/` that this phase did not create** — test modules, helper modules,
  fixtures you did not copy. Name them plainly and state that you left them untouched. The test
  author owns that directory and decides what to keep; it needs to know what is there.
- Repeat the fixture-exclusion list from the rename/metadata handoff exactly: the expanded
  Datadog names for officially sourced metrics absent from every captured fixture. Do not add
  observed metrics to this list.
- Whether the check is the minimal OpenMetrics check, or whether you added behavior beyond
  the minimum. For **each** addition — a `get_default_config` option (`rename_labels`,
  `share_labels`, `exclude_labels`, `raw_metric_prefix`, …), a custom scraper, or a custom
  `check()` — state:
  - **what** it does (the concrete transformation or probe), and
  - **why** — the endpoint-specific intent behind it: the behavior a *correct* check must
    exhibit, which is what the test author should assert against.
  - a concrete, checkable expectation wherever you can, for example: "the label `version`
    is renamed to `<prefix>_version`, so emitted metrics carry a `<prefix>_version:<value>`
    tag", or "the label `request_id` is dropped, so no emitted metric carries a
    `request_id` tag".
- The spec: confirm it is metrics-only and that `config_models/` and `conf.yaml.example`
  were regenerated from it; note the example `openmetrics_endpoint`.
- **Product requirements applied:** for each team requirement you honored, what you changed and
  where (e.g. "dropped `krakend.foo` from its endpoint mapping and metadata.csv", "renamed label
  `ver`→`version`"), so the test author can pin that the requirement holds. If no requirements
  document was provided, say so.
- The outcome of the format/lint pass, and anything still flagged or worth a human's
  attention.
