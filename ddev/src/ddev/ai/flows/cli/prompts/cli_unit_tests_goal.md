---
type: goal
name: cli_unit_tests_goal
---
Review only the unit tests this task produced, against the production code and this design
handoff. Integration and E2E tests belong to the next task. Review production code only where a
test exposes a defect in it or the worker summary reports a repair.

## Design handoff

${cli_design_memory}

The goal is met only when:

1. The tests look sound: each one verifies observable behavior at its unit's boundary, variants are
   parametrized, and none tests language or framework mechanics or only repeats a constant. Follow
   the "Writing Tests" rules of the repository's `AGENTS.md`.
2. There are no gaps in the logic: every designed command, metric, option, and failure policy
   branch has a test; parser tests assert concrete values from every capture in
   `tests/fixtures/captured/`; the runner tests prove timeout, missing binary, and error exit are
   told apart; an optional command failing still lets the others report; a changed output shape
   warns instead of reporting zeros.
3. The check tests use a strict runner stub that fails on any unexpected argv and matches each
   argv to its capture's `.meta.json`, so no command escapes coverage.
4. Captures are unchanged, and synthetic inputs are labelled and used only for cases no capture
   covers.
5. The tests pass and cover the code: run `ddev_test` yourself with pytest_args
   `["-m", "unit", "--cov=datadog_checks.<package>", "--cov-report=term-missing"]`, and confirm the
   result and that every uncovered behavior-bearing line is justified in the worker summary.

Return a concrete fix for each weak or missing test, naming the behavior it fails to verify.
