# Style

-----

These are all the checkers used by our [style enforcement](../ddev/plugins.md#style).

## [ruff][ruff-github]

An extremely fast Python linter and formatter that subsumes the roles previously played by black, isort, flake8, and several flake8 plugins. The repo's centralized configuration lives under `[tool.ruff]` in the root `pyproject.toml`; per-integration `hatch lint` envs install a pinned ruff version.

### Formatting

`ruff format` is the formatter (a drop-in for black). Quote style is set to `preserve` so existing single-quoted strings are kept as-is. Run via `ddev test -fs <integration>`.

### Linting

`ruff check` enforces the rule sets selected in `[tool.ruff.lint]`:

- `E`, `W` — pycodestyle errors and warnings
- `F` — pyflakes
- `B` — flake8-bugbear (likely bugs and design problems)
- `C` — mccabe complexity
- `G` — flake8-logging-format (consistent logging format)
- `I` — isort (`datadog_checks` is configured as a first-party namespace)
- `TID252` — flake8-tidy-imports (no relative imports of parent modules)

Run via `ddev test -ls <integration>`. Use `--fix` to auto-apply fixes where ruff can.

## Type checking

Packages opt into type checking in the `[env.collectors.datadog-checks]` section of their `hatch.toml`:

```toml
[env.collectors.datadog-checks]
check-types = true
```

The `typing` script of the `lint` environment, which `ddev test --lint` runs, then type checks the package with [ty](https://docs.astral.sh/ty/). The `lint` environment installs the package and the dependencies of its `default` environment, so ty checks imports against their real types. The configuration shared by every package ships with `ddev`, in `ddev/src/ddev/plugin/external/hatch/ty.toml`.

These options adjust the check for one package:

- `ty-files`: the files and directories to check. Defaults to the whole package.
- `ty-args`: extra [`ty check` options](https://docs.astral.sh/ty/reference/cli/#ty-check), such as `--ignore <rule>`.
- `ty-deps`: extra packages to install, such as stub packages or dependencies the `default` environment does not install.

```toml
[env.collectors.datadog-checks]
check-types = true
ty-files = [
  "datadog_checks/",
  "tests/",
]
ty-deps = [
  "types-requests",
]
```

Suppress a single diagnostic with a `# ty: ignore[<rule>]` comment on the line ty reports. ty ignores `# type: ignore[<code>]` comments that name a mypy error code.

Packages that set any `mypy-args`, `mypy-files` or `mypy-deps` option are still checked with mypy, using the `[tool.mypy]` configuration in the root `pyproject.toml`. This keeps repositories that have not migrated yet working; new packages use ty.
