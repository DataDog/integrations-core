---
type: prompt
name: cli_implement_task
---
Implement the CLI check for **${integration}** from the validated design and its captures.

## PRD

${prd}

## Design handoff

${cli_design_memory}

This task owns the production code, metadata, configuration, and manifest. The unit tests, and then
the integration and E2E tests, are the next two tasks in this conversation; do not write tests here
beyond what the scaffold creates.

1. Require the design handoff to state READY. If it states BLOCKED or has no status, call
   `stop_flow` with the unresolved requirements.
2. Run `ddev_create`. When the integration already exists, inspect and preserve prior work and
   reconcile it with the design.
3. Copy the lab folder `${lab_path}` once into the integration's `tests/docker/` with a single
   `copy_path` call, verbatim.
4. Copy the capture folder the handoff names into the integration's `tests/fixtures/captured/`
   with a single `copy_path` call. The designer discarded every capture the design does not use,
   so the folder holds exactly the captures the tests need. If a capture the handoff names is
   missing, call `stop_flow`.
5. Implement the runner, parsers, check, and metadata.csv under your standing contract, and replace
   the scaffold's example code.
6. Declare every option in spec.yaml, then complete manifest.json.
7. Run, in this order, and fix owned problems: `ddev_validate` config with sync=true,
   `ddev_validate` models with sync=true, `ddev_validate` metadata, `ddev_lint` with fmt=true, and
   `ddev_lint` without formatting. Regenerate after any later spec change.

Finish with a concise reviewer summary: changed paths, each command run with its outcome, departures
from the design and why, and incomplete requirements. Point to code and metadata instead of
repeating them.
