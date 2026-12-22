---
name: onboard-evalya
description: Use when the user asks to onboard, add, or set up an integration for evalya, create an evalya.yaml or evalya fixture, or build a full metric-coverage E2E fixture for a Datadog Agent integration in integrations-core. Drives a guided workflow that extracts the integration's OOTB dashboard and recommended-monitor metrics as the coverage target, authors a `<integration>-full` evalya task (reusing existing tests/compose files) with a seed + continuous activity-gen workload, then iterates a coverage loop until the running check emits every target metric. Triggers on "onboard <x> to evalya", "add an evalya fixture", "evalya.yaml for <x>", "full-coverage fixture". Do NOT use for writing ordinary pytest E2E tests or ddev env configs unrelated to evalya.
---

# Onboard an integration to evalya

Build a `<integration>-full` evalya fixture that spins up a live instance plus a workload that
drives the integration's check to emit **100% of the metrics used in its OOTB dashboards and
recommended monitors, with non-zero values** — a metric stuck at `0` means the workload never
exercised the code path behind it, so it does not count as covered. The
canonical exemplar is `redisdb/tests/` (`evalya.yaml`, `compose/full-coverage.compose`,
`activity-gen.sh`, `proxy/`). Read `references/redis-exemplar.md` before authoring; it is the
pattern this skill reproduces.

The target integration is given as the argument (`/onboard-evalya <integration>`). If absent, ask.

## Non-negotiables

- **Worktree first.** If in a git worktree, run `ddev config override` before anything else and
  confirm with `ddev config show` (see repo `AGENTS.md`). Every coverage measurement is wrong
  otherwise.
- **Reuse before authoring.** Prefer the integration's existing `tests/compose/*` and pytest
  fixtures over new files. Author new topology only when a target metric group demands state the
  existing environment cannot produce.
- **Scaffold + iterate, pause for bespoke work.** Generate the fixture and drive the loop
  autonomously, but when a target metric needs data the OSS service cannot emit (fields injected by
  a managed service, a proxy, etc.), stop and surface it — do not silently invent a Go proxy.
- **Never edit `config_models/*.py` or `metadata.csv` to chase coverage.** The fixture makes the
  check *emit* metrics; it does not redefine them.

## Workflow

### 1. Establish the coverage target

The coverage target is the metrics the integration puts in front of users: everything referenced
in its OOTB **dashboards** (`assets/dashboards/*.json`) and its recommended **monitors**
(`assets/monitors/*.json`). Monitors routinely alert on metrics no dashboard plots, so they are a
first-class input, not an afterthought. From the repository root, test the extractor, then run it
(policy: **all** dashboard + monitor metrics):

```shell
python3 .claude/skills/onboard-evalya/scripts/test_asset_metrics.py
python3 .claude/skills/onboard-evalya/scripts/asset_metrics.py <integration>
```

If the tests fail, stop and report it: the coverage target may be wrong. The extractor resolves
`<integration>` against the current directory and exits `0` even when nothing is found. If
`target` is empty, stop and ask: the path is wrong, the integration has no assets, or its assets
hold only log, event or security queries (true of 100+ log-only integrations). An empty target
would make the coverage loop report full coverage for nothing.

It prints `target` (the union of metrics across both asset types), `by_source` (which metrics came
from dashboards vs monitors, so you can see what monitors added), `in_metadata` (with type), and
`missing_from_metadata`. Triage `missing_from_metadata`:

- **Cross-integration metrics** (e.g. `system.*`, `docker.*`) — the check under test does not emit
  these. Exclude them from the achievable target and record why.
- **Typos / renamed / genuinely this integration's** — a real gap; keep in the target and expect
  the check to produce them, or flag to the user if it cannot.

The achievable target = `in_metadata` plus any kept `missing_from_metadata` entries. Write it down;
it is the loop's exit condition.

### 2. Map metrics to the state that produces them

**First, pin down which backend/config emits the dashboard's metric names.** Some checks emit
different metric name sets depending on configuration — OpenMetrics vs a legacy API (e.g. rabbitmq's
prometheus plugin emits `rabbitmq.erlang.*`/`*.count` names the management API never produces), or a
DBM/extended-metrics mode. Grep the check's metric maps under `<integration>/datadog_checks/` for a
few distinctive target names to determine which mode produces them, and configure the fixture's
check instance for that mode. Getting this wrong makes coverage unreachable no matter the workload.

For each target metric, read `metadata.csv` (type/unit) and the check source under
`<integration>/datadog_checks/` to learn what must be true for the check to emit it. When targets
span multiple topologies (e.g. mongo needs both a replica set for `oplog.*`/`replset.*` and sharding
for `chunks.*`), the single `<integration>-full` fixture must use the richest topology that covers
their union. Group them:

- **Always emitted** on a healthy idle instance (most gauges) — but often at `0` when idle; still
  drive them to a representative non-zero value where one is meaningful (memory in use, connected
  clients, key count).
- **State-dependent** — need seeding (replication configured, a database/collection present, a
  slow query logged, an eviction, a connected client). These drive the one-shot `seed`.
- **Rate/counter** — zero on an idle instance; need *continuous* traffic. These drive `activity-gen`.
- **Zero-by-nature** — correct value in a healthy fixture is `0` (error/failure counters,
  `*_down_since` gauges). Accept `0` here, but you must name each one and why; do not let unnoticed
  zeros hide behind this category.
- **Un-emittable by OSS** — need an injection layer. Pause and consult the user (see exemplar's
  `proxy/`); do not build one unprompted.

### 3. Inventory existing fixtures

Read `<integration>/tests/`: compose files, `conftest.py`, `common.py`, config under
`tests/config` or `tests/compose`, and how the pytest suite starts the service. Decide what to
reuse. Check for an existing `tests/evalya.yaml` — extend it rather than overwrite. Also catalog
`tests/fixtures/` (recorded endpoint payloads or API responses): these are the canned data the
step-5 fixture-backed fallback serves for metrics the live instance cannot produce.

### 4. Author the fixture

Follow `references/redis-exemplar.md`. Produce, under `<integration>/tests/`:

1. A **full-coverage compose** (reuse/extend an existing one where possible) with:
   - **mirrored container images only.** Every image an Evalya fixture pulls or builds from (compose
     `image:` entries and Dockerfile `FROM` bases) must come from
     `registry.ddbuild.io/images/mirror/<upstream image>`, not Docker Hub — Evalya builds run on
     shared GitLab builders where anonymous Docker Hub pulls intermittently fail with `403 Forbidden`.
     Confirm the exact tag or digest exists in the mirror before using it (`crane ls` /
     `crane manifest`); if it is missing, mirror it first in `ddoghq/images` (`mirror.yaml`) or pick
     a mirrored tag. Never ship a fixture referencing an unmirrored image. When a Dockerfile is
     shared with GitHub e2e tests (whose runners cannot reach `registry.ddbuild.io`), keep a Docker
     Hub default in a `FROM` `ARG` and override it with the mirror image via compose `build.args` in
     the Evalya fixture.
   - the live service (add replica/secondary topology only if a target metric needs it),
     its image tag driven by a **version override env** so a consumer can pick the service version
     from the host environment — `image: "registry.ddbuild.io/images/mirror/<service>:${<SERVICE>_VERSION:-<pinned default>}"`
     (e.g. `registry.ddbuild.io/images/mirror/envoyproxy/envoy:v${ENVOY_VERSION:-1.34.2}`), the same
     host-env pattern as `ACTIVITY_GEN`. Every service that
     runs the same engine (primary, replica, seed, activity-gen) reads the **same** var so they stay
     on one version. Keep a sensible pinned default so the fixture is reproducible with no env set.
   - a one-shot `seed` service for state-dependent metrics (`restart: "no"`,
     `condition: service_completed_successfully`),
   - a continuous `activity-gen` service running `../activity-gen.sh`, `restart: unless-stopped`,
     gated by an `ACTIVITY_GEN=0` escape hatch and `depends_on` the seed,
   - the entrypoint service gated (`depends_on` … `service_healthy` / `service_completed_successfully`)
     so one dependency pulls up the whole environment.
   - **credentials** written as a host-overridable env *with* a sane default —
     `${DB_PASSWORD:-<default>}` (or the engine's convention, e.g. `${REDIS_PASSWORD:-devops-best-friend}`,
     and a `DB_USERNAME` where the engine has one). This gives both: the task runs as-is with no env
     set, and a consumer can still customize the credential from the host environment. Set it once
     and have the broker, the healthcheck, `seed`, and `activity-gen` all read that one var, so it
     stays consistent in one place. Prefer this to a bare hardcoded literal, which runs as-is but
     can't be overridden without editing the compose.
2. An **`activity-gen.sh`** that loops the rate/counter workload, reads the connection details
   from its compose `environment:` (same variable names as the `provides.*` labels), supports
   `ACTIVITY_GEN=0` (idle but alive) and a duration cap, and logs progress. Keep it POSIX `sh`.
3. **`tests/evalya.yaml`** with a `<integration>-full` task (use the product name when it differs
   from the integration's: `redisdb` -> `redis-full`, whose entrypoint service is `info-proxy`)
   referencing the compose entrypoint service (`./compose/<file>.compose@<service>`), with:
   - `labels`: `evalya.io/publish: "true"` and `evalya.io/provides.<VAR>` for host, port, **and the
     credentials** (`{{ .hostname }}` for the host). Publish the username and password under the
     same names the check config expects (e.g. `provides.DB_USERNAME` / `provides.DB_PASSWORD`, or
     the engine's own like `provides.REDIS_PASSWORD`) so a downstream consumer inherits working
     credentials automatically rather than hardcoding them.
   - `env` for the version override, credentials, and any secret the healthcheck/consumers need —
     these are the task's configurable inputs; give each a default that matches the compose default.
   - a `healthcheck` that returns ready only when the service can actually serve the check (it must
     authenticate with the same credential vars).

   Keep any existing lightweight task (e.g. `<integration>-standalone`) alongside it.

**Inputs to document, each with a working default so the task runs unattended:** the **service
version** (`<SERVICE>_VERSION`, host-overridable), the **credentials** (`DB_USERNAME`/`DB_PASSWORD`
or engine equivalent, host-overridable with a working default), and the **workload switch**
(`ACTIVITY_GEN`, host-overridable). List them explicitly in the `tests/README.md` (step 6) with
their defaults, and note which accept a host-env override.

### 5. Close the coverage loop

Mechanism and exact commands: `references/coverage-loop.md`. In short:

1. Stand up the fixture and point the Agent at it.
2. Run the check and capture emitted metric names **and their values**:
   `ddev env agent <integration> <env> check <integration> -t 2 --json` (`-t 2` is mandatory for
   OpenMetrics checks; verify the JSON shape at runtime and fall back to
   `references/coverage-loop.md`'s alternatives if the flag differs).
3. A metric counts as covered only when it reports a **non-zero** value in some scrape; a metric
   seen only at `0` is a gap, not a win (see `references/coverage-loop.md`). Diff the non-zero
   emitted set against the achievable target. For each uncovered metric — absent or zero-only —
   escalate in this order and re-run:
   1. **Live workload** — extend `seed` (state) or `activity-gen` (traffic). Always prefer this;
      a live-produced non-zero value is the strongest evidence. For a zero-only metric, add the
      specific operation that increments it (a slow query, an eviction, a failed login, replica lag).
   2. **Fixture-backed injection** — when a metric genuinely cannot be produced live (OSS build
      can't emit it, a managed-service-only field, a version-gated metric), reuse the integration's
      existing recorded payloads under `<integration>/tests/fixtures/` instead of hand-authoring
      canned data. Serve or inject them so the check parses them and emits the metric: for
      OpenMetrics checks, expose the recorded `.txt` as an extra endpoint (a static file server, or
      an injecting proxy as in `references/redis-exemplar.md`); for HTTP-API checks, replay the
      recorded responses from a small mock. This exercises the check's real parsing and mapping,
      but the values are frozen, so it is a fallback, not the default.
4. Repeat until every target metric is non-zero, or is documented as zero-by-nature or unreachable
   (with the reason — no workload increments it, or no live/fixture path covers it). Do not claim
   100% without the diff showing non-zero values. Mark which metrics are **fixture-backed** rather
   than live, and which sit at `0`; that distinction is part of an
   honest coverage report, since a served recording is weaker evidence than a live scrape and can
   drift from the check across versions.

### 6. Document and finish

- Add/extend `<integration>/tests/README.md`: what `<integration>-full` is, the services, the
  configurable inputs with their defaults (`<SERVICE>_VERSION`, the credential vars, `ACTIVITY_GEN`)
  and how to override them, and any documented-unreachable metrics.
- If you added Python under `<integration>/` (the workload is usually `sh`), fix formatting and
  lint with `ddev test -fs <integration>` (it rewrites files), then confirm with
  `ddev test -s <integration>`. Neither reaches the skill's own scripts: step 1 tests the
  extractor's behavior, and no automated check lints or formats them.
- Open the PR as a **draft** using `.github/PULL_REQUEST_TEMPLATE.md`, set exactly one of
  `qa/required` or `qa/skip-qa` (see `AGENTS.md` for which), and leave it in draft. Do not mark it
  ready for review.
- Changelog: follow `AGENTS.md` (Changelog Management).

## Guardrails

- State each uncovered metric (absent or zero-only) and the concrete workload change that will drive
  it non-zero before editing — no speculative traffic.
- If coverage stalls because a metric needs un-emittable data, prefer serving the integration's
  existing `tests/fixtures/` recordings (see step 5) over hand-authoring canned data; a bespoke
  proxy built from scratch is a deliberate, user-approved step, not a default. Either way, mark the
  metric fixture-backed rather than reporting it as live coverage.
- Keep the diff focused on the fixture. Do not refactor the check or unrelated tests.
