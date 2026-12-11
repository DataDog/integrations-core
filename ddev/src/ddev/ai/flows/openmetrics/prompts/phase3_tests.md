---
type: prompt
name: phase3_tests
---
# Task — Write the test suite

You are building the Datadog integration for **${integration}**. The check, the spec,
endpoint mapping YAML(s), and the single `metadata.csv` already exist, and the test environment
(Docker Compose or kind) and all endpoint fixtures are in place under `tests/` — the handoff below
says which type the environment is and where it lives, which is not always the same directory from
one integration to the next. In this task you deliver the test suite for that environment type, then
run the whole suite yourself. Apply your
standing testing expertise — this prompt gives the task-specific inputs and the steps.

`tests/` may already hold files that this flow did not create. The handoff names them. Existing
test code is not a specification, but it may be usable: fold in what is genuinely right and remove
only what is irrelevant, incorrect, or duplicates the final suite. Preserve the endpoint fixtures
and test environment materialized by the preceding phase; they are required inputs, not cleanup
targets.

You also have `web_search` and `web_fetch` tools. Reach for them when something you need is not in the inputs —
how the service must be configured to expose certain metrics, what a compose variable or chart
value is for, how to generate traffic — but consult **official sources only**: the technology's official
documentation or website, or its official source repository (when the technology is open
source, its public source code is a valid source and often clearer than the docs). Never rely
on blogs, forums, or other third-party pages.

## What the check author built (validate this intent)

${build_integration_memory}

That summary is your specification of the check's custom behavior and the **intent** behind
it. Write tests that validate the intended behavior — not assertions reverse-engineered from
the implementation. Confirm the details against `check.py` itself.

## Integration directory and prefix

${rename_metrics_memory}

Use that for the integration's directory name and the **metric prefix** / `__NAMESPACE__`.

## Product requirements (mandatory)

The team defined product requirements for this integration. They are reflected in the build
(see the summary above) and are **mandatory**. Where a requirement is observable from the emitted
telemetry, pin it with an explicit assertion — if a metric was dropped, assert it is **not**
emitted; if a label was renamed, assert the renamed tag appears and the original does not. The
metadata cross-check stays the backbone; these are targeted additions on top of it.

If the block below states there are no requirements (e.g. "nothing to require"), there are no
extra requirements to test — do not invent any.

Requirements, verbatim:

```
${prd}
```

## Inputs

- **Endpoint fixtures** — use every fixture identified by the build handoff and present under
  `tests/fixtures/`.
- **The test environment** — of the type, at the directory, and defined by the files the build
  handoff reports. Confirm them by listing `tests/` and reading those files before you wire
  `conftest.py` to them.
- **`metadata.csv`** — every metric the integration is expected to emit.
- **Fixture exclusions** — use the exact expanded Datadog names from the handoff for officially
  sourced metrics absent from all captured catalogs. Apply only these names to the unit
  metadata assertion; do not exclude observed metrics.
- **`check.py`** — read it to confirm the custom behavior described above and get the exact
  `__NAMESPACE__` for the inherited health service check.
- **`assets/service_checks.json`** — declares the inherited health service check for the E2E
  metadata assertion. Apply the unit and E2E health service check assertions from your system
  instructions in addition to the metric cross-checks.
- The package `__init__` gives the check class name to import.
- The build handoff identifies the complete endpoint set and fixture paths. Treat that complete
  set as authoritative.

## Steps

1. Deliver `conftest.py`, `test_unit.py`, and `test_e2e.py`, plus `test_integration.py` for a Docker
   Compose environment (a kind environment has no integration tier). Reuse or absorb any sound
   pre-existing test code, and remove only test modules or helpers that are irrelevant, incorrect,
   or duplicate the final suite. Keep the materialized `tests/fixtures/` and test environment
   intact. Apply the complete testing contract from your system instructions to the
   endpoint and fixture set described above, plus every mandatory product requirement in this
   task. For a kind environment, build `conftest.py` in the order your system instructions give,
   which starts the environment once before the Services and readiness gates are written.

2. **Run the whole suite yourself before finishing:**
   - use `ddev_env_show`, start every concrete environment with `ddev_env_start` and `dev=true`,
     then stop each one with `ddev_env_stop` before running tests;
   - the format/lint pass (`ddev test` in format-and-fix mode);
   - the offline unit suite;
   - the **end-to-end environment** with the e2e tooling (`ddev env test`), which starts the
     environment, runs the integration inside a real Agent, and exercises the tests.

   Fix whatever fails by correcting the test wiring, the environment, or — if the check or
   spec is genuinely wrong — fixing that; do not weaken the tests to force a pass.

## Finish

Summarize the files you wrote, anything pre-existing you absorbed or deleted and why, the exact
doc-only fixture exclusions applied to the unit metadata assertion, the health service check
assertions, any targeted assertions for custom behavior, any additional live-service exclusions
and why, and the outcome of the format, unit, and end-to-end runs. A reviewer will run the full
environment against your tests again.
