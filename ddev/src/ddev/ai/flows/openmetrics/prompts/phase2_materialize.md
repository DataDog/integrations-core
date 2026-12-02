---
type: prompt
name: phase2_materialize
---
# Task — Ensure the test environment is in place and place all endpoint fixtures

You are building the Datadog integration for **${integration}**. Before any code or
tests are written, this task makes sure the ready-made inputs are in place. You only **copy** and
**locate** files here — you do not author or modify their contents.

The integration lives in the directory named after `${integration}` in
snake_case (lowercase, each run of non-alphanumeric characters replaced by a single
underscore). List the working tree if you need to confirm the exact directory name.

**Use the `copy_path` tool for every copy below.** Do not read a file and re-create it —
these inputs are large, and copying them through your response is impossible and
unnecessary. `copy_path` copies byte-for-byte on disk and creates missing parent
directories for you.

## 1 — Ensure the test environment is in place

The integration needs a real, working test environment that runs this technology and serves the
inspected endpoints. It is one of two types:

- **Docker Compose** — a compose file that starts the service in containers.
- **kind** — a local Kubernetes cluster for technologies that run on Kubernetes (Helm charts,
  operators, controllers). It is described by Kubernetes manifests, or Helm values together with
  the chart they configure, and possibly a kind cluster config and Dockerfiles.

It arrives one of two ways, and your job is to end this task knowing exactly what type it is and
where it is.

A folder holding that environment may have been supplied for this run. The path is on the next
line, and **that line is empty when no folder was supplied**:

Supplied lab folder: ${lab_path}

**If a path is given,** list it first. A lab folder holds only environment files: a compose file,
or kind manifests, Helm values, a kind cluster config, Dockerfiles, and notes. If it holds a
`conftest.py` or any other Python test file, stop and say so plainly as your outcome: test code does
not belong in the lab, and copying it into `tests/` would make pytest load it as a second
`conftest.py`. Otherwise copy that whole directory with a single `copy_path` call: to
`<integration_name>/tests/docker/` when it holds a compose file, otherwise to
`<integration_name>/tests/kind/`. This brings the entire tree across verbatim. Do not rename or
"improve" anything inside it.

**If the line is empty,** the environment is expected to be in the integration already. Find it by
listing `<integration_name>/tests/`:

- a compose file, usually under `docker/` or `compose/`, named `docker-compose.yaml`,
  `docker-compose.yml`, or something ending in `.compose`;
- or a kind environment: manifests or Helm values, usually under `kind/` or `k8s/`, or a
  `conftest.py` that calls `kind_run(`.

Leave it exactly where it is; do not move, rename, or reorganize it to match some other layout. The
tests are written around wherever it actually lives, which is why the next section asks you to
report it precisely.

Either way, read what you located — enough to report what the test author needs. That is the one
thing here worth reading rather than copying:

- **Docker Compose:** the service names, the ports it publishes, and the environment variables it
  references.
- **kind:**
  - The Helm chart, when there is one: its repository, name, and version (or the variable that
    sets it), as the lab's files state them (a README, a script, or a comment in the values file),
    and its values. A values file does not name its chart. When nothing in the lab names the
    chart's repository, name, and version, stop and say so plainly as your outcome: a human has to
    add them. Do not guess them.
  - The namespace, and the manifests to apply and their order relative to the chart.
  - For every inspected endpoint, the Kubernetes Service that exposes it — name, namespace, and
    port — so the tests can use its in-cluster URL
    (`<scheme>://<service>.<namespace>.svc.cluster.local:<port>/<path>`). The inspected URL is how this
    machine reached the caller's lab, usually `localhost` through a port-forward, so its host says
    nothing about the cluster. Match each endpoint to its workload by its path and its port (the
    container port that serves that path) and by its name, and say how you matched it. Name any
    endpoint you could not match, rather than picking one.
  - For every endpoint, its scheme (`http` or `https`, from the inspected URL and the lab's files)
    and whether it needs credentials: a bearer token (for example a controller's secured metrics
    endpoint behind Kubernetes RBAC) or a client certificate. When it needs a token, report the
    ServiceAccount, role, or `ClusterRole` the lab or chart provides for reading metrics, or that
    none is provided.
  - Where the lab's own manifests declare the workload but no Service for its metrics port, name
    the endpoint as having none, and report the workload, its pod labels, and the container port
    that serves the metrics, so the test author can write the Service. Do not invent one.
  - Where the Service would come from the chart, you cannot see it: the chart renders it from
    templates outside the lab. Report the workload and metrics port the chart's values or official
    documentation give, and mark the Service as rendered by the chart, to confirm in the cluster.
  - Any kind cluster config (its node count and any `extraPortMappings`) and any image that is
    built locally rather than pulled.

If neither branch leaves you with an environment — no path was supplied **and** there is nothing
resembling a compose file or kind environment under `tests/` — stop and say so plainly as your
outcome. Do not invent one, do not scaffold one from what you know about the technology, and do not
press on as though the environment were present.

## 2 — Place every endpoint fixture

The inspection summary below identifies one **raw exposition snapshot per endpoint** — the
verbatim body served by that metrics endpoint — plus every source path and intended fixture
path.

${inspect_endpoint_memory}

Copy **all** snapshots, one `copy_path` call per endpoint, into
`<integration_name>/tests/fixtures/` using the intended fixture names from the summary:

- one endpoint: `tests/fixtures/metrics.txt`;
- multiple endpoints: `tests/fixtures/<endpoint_name>_metrics.txt` for each endpoint.

The fixture-file count must equal the inspected-endpoint count. These are the captured
payloads the unit tests will mock. Do not open or read them — they may be large; copy each by
path. Never overwrite several endpoint snapshots into one `metrics.txt`.

## Finish

Confirm every copy succeeded (the tool reports each destination and size/file count), then
summarize:

- **What the test environment is and where** — its type (Docker Compose or kind), the directory
  relative to the integration root and the exact files that define it, and whether you copied it in
  or found it already there. Add the details listed in section 1 for its type.
- The complete endpoint-to-fixture mapping.
- Anything already under `tests/` that you did not put there — test files, helper modules — named
  but not touched, so the phases that own them know what is waiting.

Do not list file contents.
