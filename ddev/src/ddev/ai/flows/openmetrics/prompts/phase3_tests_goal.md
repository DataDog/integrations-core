---
type: goal
name: phase3_tests_goal
---
Verify that the test suite for **${integration}** is sound **and actually passes**
end-to-end. The integration directory is `${integration}` in snake_case.

## 1 — Validate and run the end-to-end environment (the decisive check)

Use `ddev_env_show` to resolve every concrete environment. Start each one with `ddev_env_start`
and `dev=true`, then stop it with `ddev_env_stop` before running tests. Stop any environment you
started even when startup fails. A startup failure means the goal is not met; report the concrete
environment error rather than treating it as a test failure.

Run the integration's end-to-end tests against the real environment with the
`ddev_env_test` tool for this integration (it runs every environment by default; use
`ddev_env_show` first if you need the environment names). This starts the test
environment, runs the integration inside a real Agent, and exercises the tests.

- If any environment **fails**, the goal is **not met**. Return `valid: false` and put
  the concrete failure (the failing test and the error/missing-metric output) in
  `reason`, so the worker can **fix the check or the spec** — not weaken the tests — and
  the run can be retried.
- If the tests cannot run for a reason the worker cannot fix — Docker, kind, kubectl, or Helm
  unavailable, an image that will not pull, no environment matrix to run — say so explicitly in `reason` and name the
  obstacle, so it is not mistaken for a test that needs another attempt.

## 2 — Confirm the tests are necessary and honest

Read the test files and confirm they genuinely exercise the integration — a suite that
passes only because it asserts nothing is **not** valid. Check that:

- `test_unit.py` mocks every inspected endpoint from its fixture (`metrics.txt` for one endpoint,
  or every `<endpoint_name>_metrics.txt` for multiple endpoints), runs each endpoint instance at
  least once and repeats it only when custom check behavior or a targeted cross-scrape assertion
  requires prior state, then makes one union metadata cross-check with `assert_metrics_using_metadata`
  (submission-type and symmetric-inclusion enabled). That cross-check is the coverage —
  it must be present and must not have been removed to force a pass. Its only permitted unit
  `exclude=[...]` entries are the exact expanded Datadog names listed in the handoff for
  officially sourced families absent from every captured catalog. Reject missing doc-only
  exclusions, any exclusion of an observed fixture metric, or any extra name introduced merely
  to make the assertion pass.
  It must not demand that one endpoint alone emit the integration-wide union. Per-metric
  `assert_metric` calls are **not** required: their absence is fine, and a long
  list of them (or a hardcoded metric-name list) is a sign of a bloated test, not a better
  one. Explicit assertions are warranted only to pin custom behavior (a renamed label or
  an injected tag).
- For a Docker Compose environment, `test_integration.py` is marked `@pytest.mark.integration`, uses the real environment,
  runs the check once unless prior-scrape state requires a second call, and makes the same metadata
  cross-check. Its live `exclude=[...]` contains the handoff's
  doc-only names when the environment does not expose them, plus only specifically justified
  families that remain absent from the live service after reasonable traffic generation. A kind
  environment has no `test_integration.py`: its endpoints are only reachable inside the cluster.
- `test_e2e.py` is marked `@pytest.mark.e2e`, asserts metrics via
  `dd_agent_check(check_rate=True)` so the Agent performs the two runs needed for rate coverage,
  and uses the same justified live exclusion list as the integration test (for kind, the same
  rules: the handoff's doc-only names plus specifically justified absent families).
- `conftest.py`'s `dd_environment` waits for every configured metrics endpoint to be healthy
  before yielding all endpoint instances.
- For a Docker Compose environment, `conftest.py` points at the integration's **actual** compose file. Locate it yourself by listing
  `tests/` — it may be under `docker/` or `compose/`, and named `docker-compose.yaml`,
  `docker-compose.yml`, or something ending in `.compose`. Any of those is correct; what matters is
  that the path in `conftest.py` resolves to the file that is really there. Do not fail an
  environment for its directory name and do not ask for it to be moved.
- For a Docker Compose environment, `conftest.py` supplies, via `docker_run(env_vars=...)`, **every** variable that
  compose references (image version tags, credentials, ports). An unset variable the
  compose needs is a likely cause of a startup failure — flag it specifically.
- For a Docker Compose environment, `conftest.py`'s ports are consistent with the compose: it must not invent arbitrary
  "non-standard" port numbers that the compose does not read (they make the health check
  wait on a port nothing is listening on). Either the compose's ports come from env vars
  and the conftest chooses them with `find_free_port`, or the conftest uses the compose's
  actual published ports. Flag a mismatch between the URL ports and what the compose binds.
- For a kind environment, `conftest.py`'s `dd_environment` creates the cluster with `kind_run`,
  installs the technology from the reported chart and manifests in a setup condition, and waits
  for real readiness, never a fixed `sleep`. Readiness means workload readiness (`kubectl wait`,
  `kubectl rollout status`, or `helm --wait`) and also a `WaitFor` on each endpoint through the API
  server's service proxy (`kubectl get --raw .../services/<service>:<port>/proxy/<path>`), whose
  function raises until the expected families are served and then returns `None`. Flag a function
  that returns the response text: `WaitFor` treats it as not ready and fails. An endpoint that
  needs credentials cannot be probed through the proxy: workload readiness alone is enough there
  when a comment says why. When the environment
  installs a Helm chart, its version comes from the Hatch environment variable; an environment of
  manifests only has no chart. Every instance URL is the in-cluster
  address of a Service that the setup creates: one from the chart or manifests, or a Service manifest
  the suite added for an endpoint without one, whose selector and target port match that
  workload. Each URL uses the endpoint's scheme from the handoff; flag an `http://` URL for an HTTPS
  endpoint. An HTTPS endpoint with a lab-generated certificate sets `tls_verify: false`, and an
  endpoint that needs a token passes one minted for a ServiceAccount that the setup binds to a role
  allowed to read every protected endpoint path, in `extra_headers`. Flag a token endpoint with no credentials or
  with `bearer_token_auth`. The cluster has one node: flag a `kind_config` with worker nodes or
  `extraPortMappings`. The fixture yields the instances together with
  `{"agent_type": "kubernetes", "kubernetes": {"kubeconfig": kubeconfig}}` so the Agent runs inside
  the cluster. Flag any `port_forward`, host port, or `localhost` URL.
- For a kind environment, the end-to-end run must actually execute `test_e2e.py`. A skipped or
  deselected e2e test is not a pass; a missing `e2e` marker or an environment with
  `e2e-env = false` is a fail the worker can fix. When kind is not installed, `kind_run` skips
  inside the fixture, and the start fails with `No E2E result file found` and `Kind not available`
  in its output: report that as an obstacle, not a test failure.
- There are no pointless or redundant tests, **and nothing extraneous is left in `tests/`**. List
  the directory: it should hold the suite files for the environment type, shared helpers that the
  suite uses, the fixtures, and the environment. The fixtures and environment are required materialized inputs
  and must be preserved. A stray test module is a fail only when it is irrelevant, incorrect, or
  duplicates the final suite; say which file and why it does not belong.
- Any assertion that inspects the effective `metrics` config considers every mapping dict,
  not only `metrics[0]`.

## 3 — Confirm the product requirements are pinned

The team defined product requirements for this integration (verbatim below, and reflected in the
worker summary). Where a requirement is observable from telemetry, the suite must pin it — a
dropped metric asserted **absent**, a renamed label asserted present with the original absent. A
stated, observable requirement with no corresponding assertion is a fail. If the block below
states there are no requirements (e.g. "nothing to require"), there is nothing to check here.

Requirements, verbatim:

```
${prd}
```

## Verdict

Pass (`valid: true`) only if the end-to-end run is green, the suite is a genuine, necessary set
of tests with the metadata cross-check intact, **and** every observable product requirement is
pinned. Otherwise fail with the specific, actionable reason.
