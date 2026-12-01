# Development Guidelines

These are the binding conventions for any change made in this repository, whether by a human or an AI agent. When one of these rules conflicts with your own default instincts (for example, general Python style conventions you'd normally apply), follow the rule below instead — it exists because the default produced a problem here before. Where a rule doesn't cover your situation, prefer the narrowest, most focused change that accomplishes the task.

Some directories have their own `AGENTS.md`/`CLAUDE.md` with narrower, directory-specific guidance (for example `clickhouse/AGENTS.md`, which covers the ClickHouse `advanced_queries` pipeline, or `ddev/src/ddev/utils/github_async/AGENTS.md`). Those files *supplement* this one — read both. Where a nested file's guidance conflicts with this one, the narrower, more specific file takes precedence for the code it covers.

## Contents

- [Maintaining This File](#maintaining-this-file)
- [Python Code Style](#python-code-style)
- [Configuration Models](#configuration-models)
- [Service Checks](#service-checks)
- [HTTP Requests](#http-requests)
- [Development Workflow](#development-workflow)
- [Pull Requests](#pull-requests)
- [Documentation](#documentation)

## Maintaining This File

- Before adding a rule, check whether it fits under an existing section. Only create a new top-level section when the rule doesn't belong anywhere else — most additions should extend an existing section, not spawn a new one.
- Keep the [Contents](#contents) list in sync with the section headings.
- Scope rules with an explicit **Applicable to:** line when they don't apply to the whole repository (see [Python Code Style](#python-code-style) or [Configuration Models](#configuration-models) for the pattern).
- Prefer directory-specific guidance in a nested `AGENTS.md`/`CLAUDE.md` over adding it here. This file is for conventions that apply repo-wide; narrow, single-directory guidance belongs next to the code it governs and should link back to this file, the way `clickhouse/AGENTS.md` does.
- State each rule once. If a rule already exists here or in a nested file, extend or correct it in place rather than restating it elsewhere.
- Justify non-obvious rules with the failure mode they prevent, but keep it to a sentence or two — this file is read by agents on every task, so verbosity has a real, recurring cost.
- When a rule becomes obsolete (the tooling changed, the pitfall no longer applies), remove it instead of leaving it to accumulate.

## Python Code Style

**Applicable to:** all Python files (`*.py`).

### Type Hints

#### Generating New Code

Add type hints to new functions and methods. Use modern syntax: prefer `str | None` over `Optional[str]`, and `list[str]` over `List[str]`.

Type simple generators as `Iterator[T]`. Use `Generator[YieldType, SendType, ReturnType]` when sent or returned values are part of their behavior.

Omit `-> None` on test functions — the return type of a test carries no information. A method that returns `None` in a `Protocol` or an abstract base class must still annotate it, because `mypy` treats an unannotated method as returning `Any`. Elsewhere either form is fine. Existing code is not being retrofitted, so expect to see both.

#### Refactoring Existing Code

When refactoring existing code, add or update type hints when they support the change, but avoid unrelated annotation-only churn. More broadly, keep diffs focused on the task at hand rather than using a refactor to rename or otherwise clean up unrelated code.

#### The Case of AnyStr

`AnyStr` is normally used to type a variable that can be either a string or bytes. It's on its way to deprecation; type parameter lists are the modern replacement. If `AnyStr` is used for several arguments in one method signature, define the function as generic instead:

```python
# Soon to be deprecated
def func(a: AnyStr, b: AnyStr):
    pass

# Preferred
def func[T: (str, bytes)](a: T, b: T):
    pass
```

This way, `a` and `b` can each be `str` or `bytes`, but can't be mixed with each other. If a single argument is present in the function, `str | bytes` is preferred instead.

### Naming: Leading Underscores

Most code in this repository belongs to applications rather than public libraries, so do not assume that every internal name needs a leading underscore. Use naming that communicates the role and intended scope of each name:

- Do not prefix class names or uppercase module constants with a leading underscore. For example, use `GitRemote` and `GIT_REMOTE_PATTERNS`, not `_GitRemote` and `_GIT_REMOTE_PATTERNS`.
- A single leading underscore is appropriate for functions, methods, attributes, and module variables that are helpers or implementation state intended only for use within their defining module or class.
- Do not add a leading underscore to framework callbacks, overridden methods, entry points, fixtures, or names imported and used by other modules.
- For reusable library code, such as `datadog_checks.base` and `ddev`, consider the documented interface, existing `__all__` declarations, and actual call sites when deciding whether a name is internal.
- Follow established naming in the surrounding code. Do not rename existing names solely to enforce this guidance.
- A leading underscore communicates intended scope; it does not enforce privacy. It has no privacy meaning for ordinary local variables, although `_` or `_name` may identify intentionally unused values.

This rule concerns the single-leading-underscore convention. It does not apply to dunder methods (`__init__`, `__repr__`, `__enter__`, `__exit__`, `__iter__`, and similar), which must use their protocol-defined names.

### Docstrings and Comments

- Use concise docstrings for straightforward behavior.
- Use longer docstrings when a public or internal interface has a non-obvious contract, constraints, side effects, or error behavior.
- Prefer self-explanatory code. Add comments to explain non-obvious reasoning, invariants, workarounds, or external constraints.
- Keep comments concise, but use multiple lines when necessary for clarity.

### Avoiding Duplication

Extract duplicated logic when it represents the same concept and a shared helper improves clarity or consistency. Do not introduce an abstraction merely because two small code blocks look similar.

### Filesystem and Subprocess Access

Use `self.os` instead of calling `open`, `os`, `shutil`, `glob`, or `subprocess` directly, so paths that come from configuration are validated at the point of use. A helper that performs such access belongs on the check, as a method, so it can reach `self.os` too.

Do not use the module-level `unchecked_os` singleton for a config-derived path. It is bound to a no-op validator, so substituting it preserves behavior and passes every test while enforcing nothing, which is harder to notice than an obvious bypass. Its name is deliberately unflattering for that reason. `ddev validate os-wrapper` enforces both rules; waive a genuinely non-config path with an inline `# SKIP_OS_WRAPPER_VALIDATION` comment stating why.

See [OS Wrapper](docs/developer/base/os-wrapper.md) for the available operations, when validation applies, and the `mock_os` test fixture.

## Configuration Models

**Applicable to:** `**/config_models/*.py`, `*/assets/configuration/spec.yaml`.

Don't modify files in `**/config_models/*.py` directly. To change those files, edit `assets/configuration/spec.yaml` and then run:

```shell
ddev validate config -s <INTEGRATION_NAME>
ddev validate models -s <INTEGRATION_NAME>
```

The exception is `config_models/validators.py`, which is generated once and never overwritten: edit it by hand for rules a single spec field cannot express, such as cross-field checks or URL parsing.

## Service Checks

**Applicable to:** newly created integrations. Existing integrations that already submit service checks are exempt.

New integrations should not add their own service checks. Use metrics and metric-based monitors instead.

The one exception is the OpenMetrics base check, which still emits a service check (e.g. `<check>.openmetrics.health`) itself. This is inherited automatically from the base class rather than something an integration author chooses to add, and is expected to change in the future. It is not a reason to add further, integration-specific service checks on top of it.

## HTTP Requests

**Applicable to:** new integrations, and PRs dedicated to moving an existing integration onto this layer (`AGNOSTIC_HTTP_CLIENT = True`). Opting in switches the whole check, so don't do it inside an unrelated change. Opted-in checks must require a `datadog-checks-base` version that includes this layer.

Make HTTP requests through the backend-neutral HTTP layer in `datadog_checks_base`, documented in `docs/developer/base/http.md`. Checks should not depend on the underlying HTTP library, so another backend can replace it without rewriting every integration and its tests.

To use the layer:

- Set `AGNOSTIC_HTTP_CLIENT = True` on the check class. Without it, clients return `requests` responses and raise `requests` exceptions, so the rules below do not hold and the `fake_http` fixture fails the test.
- Send requests through `self.http`. Construct additional clients with `AgentCheck.create_http_client()` rather than instantiating `RequestsWrapper` or a `requests.Session`.
- Catch the exceptions in `datadog_checks.base.utils.http_exceptions` (for example `HTTPClientError`), never `requests.exceptions` types.
- Use only the `HTTPClient` and `HTTPResponse` members documented in `http.md`. Anything else is an implementation detail of the current backend.
- In tests, use the `fake_http` and `fake_http_response` fixtures, or `FakeHTTPClient` and `FakeHTTPResponse` from `datadog_checks.base.stubs.http`, instead of patching `requests` or using the legacy `MockResponse`.

## Development Workflow

### Dispatcher Run Identity

Use the same identity names across Dispatcher models, manifests, CLI options, workflow inputs, and monitoring fields:

- `checkout_sha` is the immutable commit checked out and tested. For a pull request, this is GitHub's synthetic merge commit.
- `head_sha` and `head_branch` identify the pull request source. For a master push, they identify the pushed commit and `master`.
- `base_sha` and `base_branch` identify the pull request target metadata reported by GitHub. They are unset for a master push.

For a synthetic merge, `checkout_sha^1` is the target commit GitHub used to build the merge and `checkout_sha^2` is `head_sha`. Do not assume `checkout_sha^1 == base_sha`: GitHub's recorded pull request base snapshot may lag the target commit used for a newly generated synthetic merge.

Use `head_branch` and `base_branch` within the Dispatcher. Reserve `ref` for external GitHub API fields and values that may identify something other than a branch.

### Worktrees

**Applicable to:** any git worktree other than the primary checkout.

When working in a git worktree, run `ddev config override` as the first step after entering the directory. This writes a gitignored `.ddev.toml` that points the `core` repo at the current worktree.

Without this override, `ddev` resolves `core` to whatever the global configuration points at, which is usually a different worktree. Every `ddev test`, `ddev test --lint`, and `ddev env` command would then run against the wrong checkout and produce misleading results.

Verify the override took effect with `ddev config show`: the `[repos]` `core` entry should point at the current directory and be marked as an override.

If `ddev config override` cannot write the file in your environment, create `.ddev.toml` by hand at the worktree root:

```toml
repo = "core"

[repos]
core = "<absolute-path-to-this-worktree>"
```

### Testing

Run unit and integration tests with `ddev --no-interactive test <INTEGRATION>`. For example, for the pgbouncer integration, run `ddev --no-interactive test pgbouncer`.

Run E2E tests by following these steps:

1. List available environments for the integration:

   ```shell
   ddev env show <INTEGRATION>
   ```

2. Start a specific environment:

   ```shell
   ddev env start --dev <INTEGRATION> <ENV>
   ```

3. Run the E2E tests in that environment:

   ```shell
   ddev env test --dev <INTEGRATION> --envs <ENV>
   ```

4. Stop the environment when done:
   ```shell
   ddev env stop <INTEGRATION> <ENV>
   ```

Where `<ENV>` is one of the environment names listed by the `show` command. For example, for the pgbouncer integration:

```shell
ddev env show pgbouncer
ddev env start pgbouncer py3.11-1.23
ddev env test --dev pgbouncer --envs py3.11-1.23
ddev env stop pgbouncer py3.11-1.23
```

Run specific tests with `ddev --no-interactive test <INTEGRATION> --pytest-args='-k <PYTEST_FILTER_STRING>'`, for example `ddev --no-interactive test kuma --pytest-args='-k test_code_class_injection -s'`.

#### Recreating Environments

Add `--recreate` to recreate test environments from scratch:

```shell
# Unit/integration tests - recreates Hatch environments
ddev test --recreate <INTEGRATION>

# E2E tests - recreates both Hatch environments and Docker containers/volumes
ddev env test --dev --recreate <INTEGRATION> --envs <ENV>
```

For E2E tests, `--recreate` performs `docker compose down --volumes` followed by `docker compose up -d --force-recreate`.

### Writing Tests

These rules cover what to test. For how test code itself is organized in `ddev`, see `ddev/tests/AGENTS.md`.

A test must be justified by the code as it stands now. Someone reading the test with no knowledge of how the code got there should be able to see why the assertion matters. This rules out two patterns that keep showing up:

- Tests that only exist because of the development history, such as asserting the code no longer does what an earlier iteration did. There are infinitely many things the code does not do, so picking one is arbitrary. The exception is a regression test for a bug that actually shipped; it asserts the correct observable behavior and references the issue or PR.
- Tests of language or framework mechanics: that a constructor assigned the attributes passed to it, that a dataclass compares equal, that an enum has the values it was declared with, that a property returns what was just set, that a mock returns what it was configured to return.

What to do instead:

- Test observable behavior at the unit's boundary: given this input or state, what does it return, produce, or change? A test that would still pass after a reimplementation with the same contract is testing behavior; one that breaks is usually testing implementation details.
- Before adding a test, state in one sentence the bug it would catch and why that bug matters. If that sentence cannot be written, do not add the test.
- Do not repeat coverage across layers. Edge cases belong at the lowest layer that owns the logic; layers above it cover wiring and integration, so they should have fewer tests, not more.
- Parameterize variants of the same behavior with `pytest.mark.parametrize` instead of copying near-identical test functions.
- Prefer a small number of meaningful tests over a high count. Do not pad a suite to look thorough.

### Linting and Formatting

Always run linting and formatting through `ddev`; never invoke `ruff`, `black`, or `mypy` directly. CI runs them inside `ddev`'s pinned hatch lint environment, and a different locally installed version can report different results — passing locally while failing CI, or the other way around.

- Check for issues without changing anything: `ddev test --lint <INTEGRATION>` (or `-s`).
- Fix issues automatically: `ddev test -fs <INTEGRATION>`. For example, for the pgbouncer integration, run `ddev test -fs pgbouncer`.
- `-fsu`/`--fmt-unsafe` additionally applies fixes ruff marks as unsafe. Review those diffs before keeping them — "unsafe" means ruff can't guarantee the fix is behavior-preserving.

`<INTEGRATION>` is optional. Omitting it targets whichever integrations currently have uncommitted changes (`ddev`'s `changed` target) — convenient mid-task, but pass the integration name explicitly when you need to be sure of the scope, such as right before opening a PR.

### Changelog Management

Changelog entries are required for any change to a file that is shipped with the Agent. This includes Python sources under `datadog_checks/`, `pyproject.toml`, and the integration's `conf.yaml.example`. Changes limited to tests, fixtures, or developer-only assets do not need a changelog entry.
For `datadog_checks_dev` and `ddev` we also need to track changelog entries even if they are not shipped with the agent. Those are the only exception to the rule.

**IMPORTANT:** Always open the pull request first and only then add the changelog entry. The entry filename embeds the PR number; creating the file before the PR exists almost always results in the wrong number and a broken entry.

**IMPORTANT:** Do not use `ddev release changelog new` to create entries. That command resolves the repository from the active `ddev` configuration, which may not match the worktree or branch you are working in, and it can silently target the wrong repo or write to the wrong location. Create the file by hand instead.

#### How to create an entry

1. Open the PR and note the PR number (e.g. `23655`).
2. Pick the entry type from the valid list below.
3. Create the file at `<INTEGRATION>/changelog.d/<PR_NUMBER>.<TYPE>` (for example `ddev/changelog.d/23655.changed`).
4. Write a single line describing the change. End the line with a period.

#### Valid entry types

The valid types are defined in `ddev/src/ddev/release/constants.py` (`ENTRY_TYPES`):

- `added` - New features. Bumps the **minor** version (e.g., 1.0.0 → 1.1.0).
- `changed` - Backward-incompatible changes only (e.g. removing or renaming a metric or service check, removing/renaming/retyping a config option, or changing default behavior in a way that alters emitted data). Bumps the **major** version (e.g., 1.0.0 → 2.0.0). Do **not** use for non-breaking improvements — those are `added` or `fixed`.
- `deprecated` - Marks functionality as deprecated. Bumps the **minor** version.
- `removed` - Removes functionality. Bumps the **major** version.
- `fixed` - Bug fixes or internal modifications with no impact on outside users. These do not deserve a `changed` or `added` (major or minor) version bump. Bumps the **patch** version (e.g., 1.0.0 → 1.0.1).
- `security` - Security-related fixes. Bumps the **minor** version.

### Choosing `.changed`

Before writing a `.changed` entry, stop and confirm the change is genuinely breaking for an existing user. For example, it might break their current configuration, dashboards, monitors, or ingested data, or prevent them from installing the new integration version. If you cannot name specifically what breaks, it is **not** a `.changed` entry: use `added` for new capability or `fixed` for a bug fix. When in doubt, prefer the non-breaking type or ask the reviewer rather than defaulting to `.changed`.

Use a `.changed` entry when an integration raises its minimum `datadog-checks-base` version. An Agent that ships a base check below the new minimum cannot install the new integration version, even if the integration's behavior is unchanged.

### Examples

```shell
# New feature for kafka_consumer in PR #23700
echo "Bump OpenSSL in confluent-kafka to 3.4.1 on Windows." > kafka_consumer/changelog.d/23700.added

# Bug fix for sqlserver in PR #23701
echo 'Fix a bug where `tempdb` is wrongly excluded from database files metrics.' > sqlserver/changelog.d/23701.fixed
```

## Review Guidelines

These guidelines apply to automated code review (the Codex review bot). They do not relax any requirement above for code you author.

- Do not raise findings for a missing changelog entry. Changelog files are named `<INTEGRATION>/changelog.d/<PR_NUMBER>.<TYPE>`, so they can only be created after the PR number is assigned; their absence when a PR is first opened is expected rather than a defect. The requirement is already enforced by the `check_changelog` job in `.github/workflows/pr-quick-check.yml`.
- Flag tests that violate [Writing Tests](#writing-tests). For each finding, say which behavior the test fails to verify rather than only naming the pattern.
- When a PR changes the `metric_type` column in `metadata.csv`, verify that the new type uses the correct in-app (backend) type, not the submission type. The submission-to-backend mapping is defined in `datadog_checks_base/datadog_checks/base/stubs/aggregator.py` (`METRIC_TYPE_SUBMISSION_TO_BACKEND_MAP`). The valid in-app types for `metadata.csv` are `gauge`, `count`, and `rate`. The full mapping is: `gauge` → `gauge`, `rate` → `gauge`, `count` → `count`, `monotonic_count` → `count`, `counter` → `rate`, `histogram` → `rate`, `historate` → `rate`. For example, a metric submitted as a `rate` should appear as `gauge` in `metadata.csv`, and a metric submitted as a `monotonic_count` should appear as `count`.

## Pull Requests

- Always open PRs in draft mode unless the user explicitly asks otherwise. Never mark a PR ready for review or request reviewers yourself: that notifies code owners, so it is the human author's decision. Tell the user once all CI checks pass (`gh pr checks <PR> --repo DataDog/integrations-core --watch`; relaunch it if it times out).
- Always populate the PR body using `.github/PULL_REQUEST_TEMPLATE.md`, keep its visible text at or below 3,000 characters, and make the required sections minimal but complete. In `Motivation`, explain how the change fits into any larger project or related PRs, and link the references a reviewer needs to evaluate the change (e.g. the Jira ticket, upstream docs or changelog for a behavior or version change, related PRs), not every source you consulted. Do not omit, rename, or reorder the template sections, or add unrelated sections.
- Before handing the PR to the user, check each item in the template's `Checklist before requesting review` by following the `How to verify` instructions hidden under it, and tick only the items you verified. Tell the user about anything you could not verify. Never tick the human-author item; only the human author may tick it. The `pr-description` validation fails until every item is ticked and the description is within the length limit.
- Keep PR titles short and descriptive in plain words. Do not use conventional-commit prefixes (`feat:`, `fix:`, `chore:`).
- Every PR must declare a QA decision via a label. Set exactly one of `qa/required` or `qa/skip-qa`; the `qa-label` validation fails until one is set. Whether a change needs QA is a team decision, not something to infer from the diff. PRs that only change code owned exclusively by `@DataDog/agent-integrations` in `.github/CODEOWNERS` always use `qa/skip-qa`, never `qa/required`. Otherwise, unless another rule in your context settles it, ask the user which label to use.
- Push the branch and open the PR before adding the changelog entry so the entry filename can reference the real PR number.

## Documentation

### New Files Added

When a new file is added, make sure to make it available through the navigation configuration in the mkdocs file. If it is not clear where it should go, ask.

### Style

Maintain a consistent style: technical and professional. Do not start lines or paragraphs with an inline code span.

Repository prose is Markdown, not reStructuredText. Use Markdown single-backtick inline code in documentation,
comments, docstrings, changelog entries, and similar prose; do not use reStructuredText double-backtick inline
literals or roles. Existing uses are legacy, not a style precedent. Update them only when the surrounding prose is
otherwise in scope.
