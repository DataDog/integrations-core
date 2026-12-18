---
type: goal
name: cli_implement_goal
---
Review only what this task produced: the production code (runner, parsers, check), metadata.csv,
spec.yaml and its generated files, manifest.json, and the copied lab and captures. Tests belong to
the next tasks: do not review or run them. Read the files once and check
that the implementation makes sense; do not research the vendor or audit every line.

The goal is met only when:

1. The repository's `AGENTS.md` principles hold for the changed code: modern type hints on new
   functions; no leading underscore on classes or uppercase constants; concise docstrings and
   comments only for non-obvious reasons; no duplicated logic; configuration declared in spec.yaml
   with only `validators.py` edited by hand under `config_models/`; no service checks; no changelog
   entry.
2. The implementation matches the design handoff: every designed command and metric exists, or the
   departure is explained in the worker summary; submission types, metadata backend types, and
   units agree.
3. The runner uses `subprocess.run` with an argv list, no shell, and a timeout, and tells apart a
   timeout, a missing binary, and a non-zero exit. Parsers check the output's shape and raise on a
   mismatch instead of returning zeros. The check follows the design's failure policy and reports
   availability as a metric.
4. No setting can choose or extend the program that runs: the binary setting is one path, never
   split; every binary, command, and file path option has `require_trusted_provider: true`;
   subcommands and flags are in code; a setting supplies only a value in a fixed position (the
   argument of a fixed flag or an expected positional), as its own argv word; `sudo` is a yes/no
   setting; no environment variable comes from a free-form setting; secrets stay out of logs.
5. When the design includes log files, spec.yaml has a `logs` example for each, with its default
   path and `source`, in the order of the lab's `DD_LOG_<N>` mounts.
6. The lab is in `tests/docker/`, and `tests/fixtures/captured/` holds the captures the handoff
   names, copied from the capture folder and not edited since.

Return concrete fixes for each failed criterion. Do not require tests, live runs, or behavior the
design records as unsupported.
