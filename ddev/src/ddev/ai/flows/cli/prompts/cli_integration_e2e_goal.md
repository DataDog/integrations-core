---
type: goal
name: cli_integration_e2e_goal
---
Review only the integration and E2E work this task produced: the wrapper, `tests/conftest.py`,
the assertion helper, `tests/test_integration.py`, `tests/test_e2e.py`, `hatch.toml`, and any change
to `tests/docker/`. The unit tests were already accepted; re-check them only when production code
changed in this task.

## Design handoff

${cli_design_memory}

Run the tests yourself instead of trusting the worker summary: `ddev_test` with pytest_args
`["-m", "integration"]`, then `ddev_env_test`, and `["-m", "unit"]` when production code changed in
this task. On a repair review, rerun only the tiers the repair could affect.

The goal is met only when:

1. The tests reach the binary through a test-only wrapper that passes argv, stdout, stderr, and the
   exit code through unchanged, and the production binary setting is still one path. No
   `docker exec` string was put in the binary setting.
2. `tests/docker/` still runs what the designer captured: any change is test wiring only.
3. The integration test runs the real check against the lab and passes when you run it.
4. A real `dd_agent_check` E2E passes, not skipped, when you run it with `ddev_env_test`, and no
   environment the worker started is still active (`ddev_env_show` lists active ones). The only exception is an E2E exception
   a human accepted in the PRD, which the worker summary must quote.
5. The shared helper asserts every metric the lab produces deterministically with its expected tag
   values, excludes only comment-justified timing-dependent metrics, and checks symmetric metadata
   and that all metrics are covered.
6. Version variables come from a Hatch matrix axis with every targeted version the design handoff
   gives an image tag for, and both tiers ran on each; no environment was renamed or removed to work
   around host state.
7. Every failed command is classified as integration-owned and repaired, integration-owned and
   unresolved, or external, and external failures record the exact command and error.
8. If production code changed, the unit tests still pass when you run them.
9. When the design includes log files and the lab mounts them from `DD_LOG_<N>`, the tests pass
   `mount_logs=True`, and the worker summary shows the Agent tailing each file with bytes read, or
   reports log collection as unverified with the reason.

Return `valid: false` with a concrete fix when an assertion is weak, wiring is wrong, or an
attainable run fails. An external failure is not a pass.
