---
type: prompt
name: cli_integration_e2e_task
---
Run **${integration}** against the real lab: an integration test of the check on this host, then an
E2E test in a real Agent.

Both tiers run the real check against the real binary in the lab in `tests/docker/`. The unit tests
already cover edge cases with deterministic inputs; these tiers prove the wiring, so keep them small
and do not repeat unit-test cases.

## Make sure the design lab is gone

Before starting anything, check with `docker` that nothing of the design lab's Compose project
(`togo-<integration>`, named in the design handoff) is left. If the design phase left it running,
bring it down with its volumes. Never stop or remove a container this run
did not start; if one, such as the user's own copy of the lab, holds a container name the lab needs,
call `stop_flow` and ask the user to stop it.

## Reach the binary through a test-only wrapper

The check's binary setting stays one path. To run it against the lab, the tests point that setting
at a small test-only wrapper that runs `docker exec <container> <program path> "$$@"` with no `-t` or
`-i`, so argv, stdout, stderr, and the exit code pass through unchanged. Only where the process runs
changes, so the check still runs its real runner and parsers on the real binary. Never put
`docker exec` in the binary setting itself: that only works when the check splits its setting into
words, which it must not do.

- Keep the wrapper under `tests/`. `create_file` cannot set the executable bit, so the session
  fixture makes it executable (`os.chmod`) before the check runs.
- The integration test runs the check on this host, with the setting pointing at the wrapper's path
  here.
- The E2E test runs the check in the Agent container. Through the E2E metadata, mount the wrapper
  and `/var/run/docker.sock` into it with `docker_volumes`, and install the Docker CLI with
  `start_commands`; point the setting at the wrapper's path inside the Agent container.
- Resolve the lab container from a name the lab pins or one the fixture controls, never from a
  guess.

## Environment and tests

- In `tests/conftest.py`, one session-scoped `dd_environment` starts the lab's Compose file with
  `docker_run` and yields the E2E instance and metadata. Use `wait_for_health=True` when every
  long-running service has a healthcheck; otherwise wait with `conditions` that prove the binary
  answers (for example running the primary command through the wrapper). E2E sessions skip the body
  of `dd_environment`, so store values computed in it with `dd_save_state` and read them back with
  `dd_get_state` in the fixtures the E2E test uses.
- Compose variables that select a product version come from a Hatch matrix axis mapped through
  `[envs.default.overrides]`, with no hard-coded fallback in tests. The axis has one value for each
  targeted version the design handoff gives an image tag for, the lab's own version first. The
  captures come from one version, so these tiers are the only proof for the others: a failure on
  one of them is a finding to repair or report, never a reason to drop that version.
  Set this up before the first `ddev_env_show`, because it renames the environment.
- Put one assertion helper in `tests/common.py`. It asserts every metric the lab produces
  deterministically with its expected tag values, lists timing- or state-dependent metrics in a
  named constant with a justifying comment and asserts them with `at_least=0`. Remove those names
  from the metadata mapping returned by `get_metadata_metrics()`, then call
  `aggregator.assert_metrics_using_metadata(filtered_metadata, check_symmetric_inclusion=True,
  check_submission_type=..., exclude=...)` and `aggregator.assert_all_metrics_covered()`. The
  helper takes `check_submission_type` and passes it on. Never exclude a metric the lab should
  produce.
- `tests/test_integration.py` (`pytest.mark.integration`, using `dd_environment`) runs the real
  check once with `dd_run_check` and calls the helper with `check_submission_type=True`: the check
  runs in-process, so the aggregator holds submission types.
- `tests/test_e2e.py` (`pytest.mark.e2e`) runs `dd_agent_check` and calls the helper with
  `check_submission_type=False`, because the Agent reports backend types; use `rate=True` when a
  metric needs two samples.
- When the lab's Compose file mounts `$${DD_LOG_<N>}`, pass `mount_logs=True` to `docker_run`
  and include `agent_type: docker` in the yielded E2E metadata; the pytest plugin requires this
  explicit value to forward the shared log volumes. `mount_logs` creates one file per spec
  `logs` example (entry N is `DD_LOG_<N>`), mounts it into the Agent, and sets that entry as the
  Agent's logs configuration; the product appends to the mounted file. Never set `DD_LOG_<N>`
  or create those files yourself: a log bind-mount failure usually means `mount_logs` is missing.

## Run

1. `ddev_lint` with fmt=true.
2. `ddev_test` with pytest_args `["-m", "integration"]`. Debug the wiring here, where it is fast.
3. `ddev_env_show`, then `ddev_env_test` for the discovered environments. It starts and stops the
   environment itself; if you start one with `ddev_env_start`, stop it with `ddev_env_stop`.
4. When the design includes log files: `dd_agent_check` cannot observe file logs. Start the
   environment with `ddev_env_start` (`dev=true`), check the Agent status inside its
   `dd_<integration>_<environment>` container with `docker exec` until each file is tailed with
   bytes read, and finish with `ddev_env_stop`. Use only commands that return; never follow or
   stream logs. If tailing cannot be observed, report log collection as unverified.
5. If production code changed in this task, rerun the unit tests (`["-m", "unit"]`).
6. `ddev_lint` without formatting.

A reachable lab or a healthy container is not a passing E2E; a skipped E2E is not a pass. When an
external failure blocks a tier, follow your standing contract.

Finish with a concise reviewer summary: test and wrapper paths, each command with its outcome and
counts, repairs and why, changes to `tests/docker/`, and what neither tier verifies (the binary on
the Agent's own host, the Agent user's permissions, `sudo`), for the README.
