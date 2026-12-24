from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import shlex
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

import click
import httpx
from httpx import HTTPStatusError
from packaging.version import Version
from pydantic import ValidationError

from ddev.utils.git import GitRepository
from ddev.utils.github_errors import GitHubAuthenticationError

from .build_agent import BUILD_AGENT_YAML_PATH, find_build_agent_template_main_branch_matches
from .create import BRANCH_NAME_REGEX

if TYPE_CHECKING:
    from ddev.cli.application import Application
    from ddev.utils.github import PullRequest
    from ddev.utils.github_async import AsyncGitHubClient

DATADOG_AGENT_OWNER = 'DataDog'
DATADOG_AGENT_REPO = 'datadog-agent'
DATADOG_AGENT_DEFAULT_BRANCH = 'main'
DATADOG_AGENT_PR_LABELS = ('qa/no-code-change', 'changelog/no-changelog')
RELEASE_JSON_PATH = 'release.json'
UPDATE_BUILD_AGENT_YAML_WORKFLOW = 'update-build-agent-yaml.yml'
# The dd-octo-sts policy grants PR-writing credentials only to this workflow on master.
UPDATE_BUILD_AGENT_YAML_WORKFLOW_REF = 'master'
RELEASE_INPUT_REGEX = re.compile(r'^(\d+\.\d+)(\.x)?$')
# Sentinel used by `--rc` when the user provides the flag without a value.
# Chosen so that `--rc auto` (which users could plausibly type) is rejected by `_parse_rc_value`
# rather than silently treated as bare `--rc`.
RC_AUTO = '__rc_auto_sentinel__'


@click.command
@click.option(
    '--release',
    '-r',
    'release',
    default=None,
    help=(
        'Release to tag, e.g. `7.56` or `7.56.x`. '
        'If omitted, the current branch must be a release branch and you will be prompted to confirm.'
    ),
)
@click.option(
    '--ref',
    'ref',
    default=None,
    help=(
        'Commit (SHA, tag, or ref) to tag instead of the tip of the release branch. '
        'Must resolve to a commit that is an ancestor of `origin/<release-branch>`.'
    ),
)
@click.option(
    '--final',
    'final',
    is_flag=True,
    default=False,
    help='Tag a final release. Mutually exclusive with `--rc`.',
)
@click.option(
    '--rc',
    'rc',
    is_flag=False,
    flag_value=RC_AUTO,
    default=None,
    help=(
        'Tag a release candidate (default). Pass `--rc` alone to auto-suggest the next RC number, '
        'or `--rc N` to pin the RC number explicitly. Mutually exclusive with `--final`.'
    ),
)
@click.option(
    '--yes',
    '-y',
    'yes',
    is_flag=True,
    default=False,
    help='Skip yes/no confirmation prompts and assume the user always answered yes.',
)
@click.option(
    '--skip-open-pr-check',
    is_flag=True,
    default=False,
    show_default=True,
    help='Skip checking GitHub for open PRs targeting this release branch before tagging.',
)
@click.option(
    '--skip-pr-creation',
    is_flag=True,
    default=False,
    help=(
        'Skip opening the datadog-agent PR that pins `INTEGRATIONS_CORE_VERSION` and only create and '
        'push the tag. Useful when the PR already exists or was opened manually.'
    ),
)
@click.pass_obj
def tag(
    app: Application,
    release: str | None,
    ref: str | None,
    final: bool,
    rc: str | None,
    yes: bool,
    skip_open_pr_check: bool,
    skip_pr_creation: bool,
) -> None:
    """
    Tag a release branch with a release-candidate or final-release tag.

    The command always operates against `origin/<release-branch>` after fetching: it does not
    check out or modify any local branch. The release branch is determined as follows:

    \b
    - If `--release` is given (e.g. `7.56` or `7.56.x`), that branch is used.
    - If `--release` is omitted and you are on a release branch, you are prompted to confirm
      tagging that branch (use `--yes` to skip the prompt).
    - If `--release` is omitted and you are not on a release branch, the command aborts and
      asks you to pass `--release`.

    Tag-type selection:

    \b
    - `--rc` (default) tags a release candidate. Pass `--rc N` to pin the RC number; pass
      `--rc` alone to auto-suggest the next available RC. The command warns (but does not
      abort) if the requested number leaves a gap in the RC sequence.
    - `--final` tags a final release; mutually exclusive with `--rc`.

    Other options:

    \b
    - `--ref <commit>` tags an arbitrary commit instead of the branch tip. The commit must be
      an ancestor of `origin/<release-branch>`. Useful when later commits should not be
      included in the tag.
    - `--yes/-y` skips all yes/no confirmations (target-branch, backward-RC, final tag).
    - `--skip-open-pr-check` skips the GitHub query for open PRs targeting the branch.
    - `--skip-pr-creation` skips the datadog-agent pin PR and only creates and pushes the tag.

    The datadog-agent PR pinning `INTEGRATIONS_CORE_VERSION` is opened before the tag is pushed; if it
    cannot be created, the command aborts without having pushed the tag.
    """
    if final and rc is not None:
        raise click.UsageError('`--final` and `--rc` are mutually exclusive.')
    is_rc = not final
    pinned_rc = _parse_rc_value(rc) if is_rc else None

    current_branch = app.repo.git.current_branch()
    target_branch = _resolve_target_branch(app, release, yes, current_branch)

    git = app.repo.git
    app.display_waiting('Fetching from origin...')
    git.fetch_tags()
    _ensure_branch_on_origin(app, git, target_branch)

    tag_ref = _resolve_tag_ref(app, git, target_branch, ref)
    effective_ref = tag_ref if tag_ref is not None else f'origin/{target_branch}'

    build_agent_yaml_needs_update = _warn_if_build_agent_yaml_stale(app, git, effective_ref)
    new_tag = _compute_new_tag(app, git, target_branch, is_rc, pinned_rc, yes)
    _confirm_tagging(app, target_branch, new_tag, tag_ref, yes, skip_open_pr_check)

    if not skip_pr_creation:
        _open_datadog_agent_bump_pr(app, git, target_branch, new_tag, effective_ref)

    _create_and_push_tag(app, git, new_tag, effective_ref)

    if build_agent_yaml_needs_update:
        _trigger_build_agent_yaml_update_workflow(app, target_branch)


def _warn_if_build_agent_yaml_stale(app: Application, git: GitRepository, ref: str) -> bool:
    """Warn (and return True) if `.gitlab/build_agent.yaml` at `ref` still points to `main`."""
    if not _build_agent_yaml_points_to_main(git, ref):
        return False
    # Recovery path for release branches cut before build_agent.yaml was updated.
    app.display_warning(
        "`.gitlab/build_agent.yaml` still points to `main`.\n"
        "The update PR may not have been created or merged yet.\n"
        "Will trigger the workflow after the tag is pushed.\n"
        "Tagging will continue."
    )
    return True


def _compute_new_tag(
    app: Application,
    git: GitRepository,
    target_branch: str,
    is_rc: bool,
    pinned_rc: int | None,
    yes: bool,
) -> str:
    """Compute the new tag string, validating RC bounds, existence, gaps, and backward moves."""
    major_minor_version = target_branch.replace('.x', '')
    this_release_tags = sorted(
        (
            Version(t)
            for t in set(git.tags(glob_pattern=major_minor_version + '.*'))
            # We take 'major.minor.x' as the branch name pattern and replace 'x' with 'patch-rc.number'.
            # We make the RC component optional so that final tags also match our filter.
            if re.match(BRANCH_NAME_REGEX.pattern.replace('x', r'\d+(\-rc\.\d+)?'), t)
        ),
        reverse=True,
    )
    last_patch, last_rc = _extract_patch_and_rc(this_release_tags)
    last_tag_was_final = last_rc is None
    new_patch = last_patch + 1 if last_tag_was_final else last_patch
    new_tag = f'{major_minor_version}.{new_patch}'
    if not is_rc:
        return new_tag

    new_rc_guess = 1 if last_tag_was_final else last_rc + 1
    if pinned_rc is not None:
        next_rc = pinned_rc
    elif yes:
        next_rc = new_rc_guess
        click.echo(f'Using auto-suggested RC number: {next_rc}')
    else:
        next_rc = click.prompt(
            'What RC number are we tagging? (hit ENTER to accept suggestion)',
            type=int,
            default=new_rc_guess,
        )
    if next_rc < 1:
        # Only reachable for the interactive prompt — `--rc N` is validated up-front in
        # `_parse_rc_value`.
        app.abort('RC number must be at least 1.')
    new_tag += f'-rc.{next_rc}'
    if Version(new_tag) in this_release_tags:
        app.abort(f'Tag {new_tag} already exists. Switch to git to overwrite it.')
    _warn_on_rc_gap(app, next_rc, new_rc_guess, target_branch)
    if not last_tag_was_final and next_rc < last_rc:
        click.secho('!!! WARNING !!!')
        if not _confirm(
            yes,
            f'The latest RC is {last_rc}. '
            'You are about to go back in time by creating an RC with a number less than that. Are you sure? '
            '[y/N]',
        ):
            app.abort('Did not get confirmation, aborting. Did not create or push the tag.')
    return new_tag


def _confirm_tagging(
    app: Application,
    target_branch: str,
    new_tag: str,
    tag_ref: str | None,
    yes: bool,
    skip_open_pr_check: bool,
) -> None:
    """Surface open-PR warnings and get confirmation for the whole tagging run.

    `tag_ref` is the user-resolved commit when `--ref` was explicitly provided (used for the
    "at <sha>?" prompt suffix).
    """
    prs = _check_open_prs(app, target_branch, skip_open_pr_check)

    prompt = f'Create and push this tag: {new_tag}?'
    if prs:
        prompt = f'Open PRs found targeting {target_branch}. Create and push this tag anyway: {new_tag}?'
    if tag_ref is not None:
        prompt = prompt.rstrip('?') + f' at {tag_ref}?'

    if not _confirm(yes, prompt):
        app.abort('Did not get confirmation, aborting. Did not create or push the tag.')


def _create_and_push_tag(app: Application, git: GitRepository, new_tag: str, effective_ref: str) -> None:
    """Create and push the tag. Runs last so no earlier failure can leave the tag without its PR.

    `effective_ref` is what `git tag` keys off — either the user-resolved commit from `--ref`, or
    `origin/<release-branch>` when `--ref` was not supplied.
    """
    try:
        click.echo(git.tag(new_tag, message=new_tag, ref=effective_ref))
        click.echo(git.push(new_tag))
    except OSError as e:
        app.abort(
            f'Failed to create or push tag `{new_tag}`: {e}\n'
            f'If the tag exists locally but was not pushed, finish with `git push origin {new_tag}`.'
        )


def _parse_rc_value(rc: str | None) -> int | None:
    if rc is None or rc == RC_AUTO:
        return None
    try:
        value = int(rc)
    except ValueError as e:
        raise click.UsageError(f'`--rc` value must be a positive integer, got `{rc}`.') from e
    if value < 1:
        raise click.UsageError(f'`--rc` value must be a positive integer, got `{rc}`.')
    return value


def _resolve_target_branch(app: Application, release: str | None, yes: bool, current_branch: str) -> str:
    if release is not None:
        match = RELEASE_INPUT_REGEX.match(release)
        if match is None:
            raise click.UsageError(f'Invalid `--release` value: `{release}`. Must look like `7.56` or `7.56.x`.')
        return f'{match.group(1)}.x'

    if BRANCH_NAME_REGEX.match(current_branch) is None:
        app.abort(
            f'Current branch `{current_branch}` is not a release branch. '
            f'Pass `--release <X.Y[.x]>` to choose the release branch to tag.'
        )

    if not _confirm(yes, f'You are on release branch `{current_branch}`. Tag this release?'):
        app.abort('Did not get confirmation, aborting. Did not create or push the tag.')
    return current_branch


def _ensure_branch_on_origin(app: Application, git: GitRepository, branch: str) -> None:
    try:
        output = git.capture('ls-remote', '--heads', 'origin', branch)
    except OSError as e:
        app.abort(f'Failed to query `origin` for branch `{branch}`: {e}')
    if not any(line.strip() for line in output.splitlines()):
        app.abort(f'Release branch `{branch}` does not exist on `origin`.')


def _resolve_tag_ref(app: Application, git: GitRepository, target_branch: str, ref: str | None) -> str | None:
    if ref is None:
        return None
    commit_sha: str | None = None
    try:
        commit_sha = git.capture('rev-parse', '--verify', f'{ref}^{{commit}}').strip()
        git.capture('merge-base', '--is-ancestor', commit_sha, f'origin/{target_branch}')
    except OSError as e:
        if commit_sha is None:
            app.abort(f'`--ref` value `{ref}` does not resolve to a commit: {e}')
        app.abort(
            f'`--ref` value `{ref}` (resolved to `{commit_sha}`) is not an ancestor of '
            f'`origin/{target_branch}` (or `git merge-base` itself failed): {e}'
        )
    return commit_sha


def _warn_on_rc_gap(app: Application, next_rc: int, expected_rc: int, branch: str) -> None:
    if next_rc <= expected_rc:
        return
    missing = list(range(expected_rc, next_rc))
    missing_list = ', '.join(str(n) for n in missing)
    suggested_rc = missing[0]
    app.display_warning(
        f'Requested RC {next_rc} skips ahead of the next available RC ({expected_rc}). '
        f'Missing RC number(s): {missing_list}.\n'
        f'To fill the gap later, run: '
        f'ddev release branch tag --release {branch} --rc {suggested_rc} --ref <commit>'
    )


def _check_open_prs(app: Application, target_branch: str, skip_open_pr_check: bool) -> list[PullRequest]:
    if skip_open_pr_check:
        return []
    httpx_logger = logging.getLogger('httpx')
    previous_level = httpx_logger.level
    httpx_logger.setLevel(logging.WARNING)
    try:
        prs = app.github.list_open_pull_requests_targeting_base(target_branch)
    except GitHubAuthenticationError:
        raise
    except Exception as e:
        click.secho(f'Warning: unable to check for open PRs: {e}', fg='yellow')
        return []
    finally:
        httpx_logger.setLevel(previous_level)

    if prs:
        click.secho('!!! WARNING !!!', fg='yellow')
        click.secho(f'Found {len(prs)} open PR(s) targeting base branch {target_branch}:', fg='yellow')
        for pr in prs[:20]:
            click.secho(f'  - #{pr.number} {pr.title} ({pr.html_url})', fg='yellow')
        if len(prs) > 20:
            click.secho(f'  ... and {len(prs) - 20} more', fg='yellow')
    return prs


def _confirm(yes: bool, prompt: str) -> bool:
    if yes:
        click.echo(f'{prompt} [auto-yes]')
        return True
    return click.confirm(prompt)


def _build_agent_yaml_points_to_main(git: GitRepository, ref: str) -> bool:
    try:
        content = git.show_file(BUILD_AGENT_YAML_PATH, ref)
    except OSError:
        return False
    return bool(find_build_agent_template_main_branch_matches(content))


def _trigger_build_agent_yaml_update_workflow(app: Application, branch_name: str) -> None:
    try:
        app.github.dispatch_workflow(
            UPDATE_BUILD_AGENT_YAML_WORKFLOW,
            UPDATE_BUILD_AGENT_YAML_WORKFLOW_REF,
            {'branch': branch_name},
        )
    except GitHubAuthenticationError:
        app.display_warning(
            f'The tag was pushed, but `{UPDATE_BUILD_AGENT_YAML_WORKFLOW}` could not be triggered.\n'
            f'To trigger it manually: gh workflow run {UPDATE_BUILD_AGENT_YAML_WORKFLOW} -f branch={branch_name}'
        )
        raise
    except HTTPStatusError as e:
        app.display_warning(
            f'Warning: unable to trigger `{UPDATE_BUILD_AGENT_YAML_WORKFLOW}`: {e}\n'
            f'To trigger it manually: gh workflow run {UPDATE_BUILD_AGENT_YAML_WORKFLOW} -f branch={branch_name}'
        )
    else:
        app.display_success(
            f'Dispatched `{UPDATE_BUILD_AGENT_YAML_WORKFLOW}`; check the workflow run for PR creation status.'
        )


class _AgentBumpPrError(Exception):
    """Recovery instructions for the user when the datadog-agent bump PR cannot be created.

    The message is the user-facing failure body; the caller appends the fact that the tag was
    not pushed and how to proceed.
    """


@contextmanager
def _bump_pr_recovery(context: str, recovery: str = '') -> Iterator[None]:
    """Run one datadog-agent API step, converting its failures to recovery instructions.

    `GitHubAuthenticationError` propagates untouched so the central handler aborts with the
    actionable token message, like in every other command. Any other GitHub/HTTP failure raises
    `_AgentBumpPrError` whose body is `{context}: {error}`, followed by `recovery` when given.
    """
    try:
        yield
    except GitHubAuthenticationError:
        raise
    except (httpx.HTTPError, ValidationError) as e:
        message = f'{context}: {e}'
        if recovery:
            message = f'{message}\n{recovery}'
        raise _AgentBumpPrError(message) from e


def _open_datadog_agent_bump_pr(
    app: Application, git: GitRepository, target_branch: str, new_tag: str, effective_ref: str
) -> None:
    """Open a PR on datadog-agent pinning `INTEGRATIONS_CORE_VERSION` to the commit the tag will name.

    Runs before the tag is created, so a failure aborts with nothing created yet and the command can
    simply be rerun. Authentication errors are left to the central handler, like in every other
    command. The pin is the integrations-core commit SHA that `effective_ref` (what the tag will be
    placed on) resolves to. It is built through the async GitHub client so no local checkout of
    datadog-agent is required.
    """
    from ddev.utils.github_async import async_github_client

    try:
        commit_sha = git.capture('rev-parse', '--verify', f'{effective_ref}^{{commit}}').strip()
    except OSError as e:
        app.abort(f'Failed to resolve the datadog-agent pin commit SHA for `{effective_ref}`: {e}')

    token = app.config.github.token
    if not token:
        app.abort(
            'A GitHub token is required to open the datadog-agent bump PR.\n'
            'Set `github.token` in your ddev config (`ddev config set github.token <token>`) and rerun, '
            'or rerun with `--skip-pr-creation` to push the tag without the PR.'
        )

    head_branch = f'integrations-core/bump-{new_tag}'
    title = f'Bump integrations-core to {new_tag}'
    body = (
        f'Pins `INTEGRATIONS_CORE_VERSION` in `release.json` to `{commit_sha}`, '
        f'the integrations-core commit tagged `{new_tag}` on `{target_branch}`.'
    )

    async def run() -> tuple[str, str | None]:
        async with async_github_client(token=token) as client:
            agent_base_branch, base_sha = await _resolve_agent_base_branch(client, target_branch)
            is_fallback = agent_base_branch == DATADOG_AGENT_DEFAULT_BRANCH
            pr_body = body
            if is_fallback:
                app.display_warning(
                    f'Branch `{target_branch}` does not exist on {DATADOG_AGENT_OWNER}/{DATADOG_AGENT_REPO} yet; '
                    f'falling back to `{agent_base_branch}` (opening PR as draft).'
                )
                pr_body = (
                    f'> [!WARNING]\n'
                    f'> **Do not merge this PR into `{agent_base_branch}`.**\n'
                    f'> `{target_branch}` did not exist on `{DATADOG_AGENT_OWNER}/{DATADOG_AGENT_REPO}` when '
                    f'`{new_tag}` was tagged.\n'
                    f'> Once `{target_branch}` is cut, retarget this PR to `{target_branch}` and verify the diff '
                    f'contains only the `release.json` pin (if unrelated `{agent_base_branch}` commits appear, '
                    f'cherry-pick the pin onto a fresh branch from `{target_branch}`). Mark it ready for review '
                    f'only once it contains just the pin.\n\n'
                    f'{body}'
                )
            app.display_waiting(
                f'Opening datadog-agent PR to bump integrations-core to {new_tag} ({commit_sha}) '
                f'against `{agent_base_branch}`...'
            )
            pr_url = await _create_agent_bump_pr(
                app, client, agent_base_branch, base_sha, head_branch, commit_sha, title, pr_body, draft=is_fallback
            )
            return agent_base_branch, pr_url

    try:
        with _bump_pr_recovery('a datadog-agent API request failed'):
            agent_base_branch, pr_url = asyncio.run(run())
    except _AgentBumpPrError as e:
        app.abort(
            f'The datadog-agent bump PR could not be created:\n{e}\n'
            f'The tag `{new_tag}` was not pushed. Fix the problem above and rerun the command, or rerun '
            f'with `--skip-pr-creation` to create and push the tag without the PR.'
        )
    if pr_url is None:
        app.display_info(
            f'`{RELEASE_JSON_PATH}` on `{agent_base_branch}` already pins `{commit_sha}`; skipping datadog-agent PR.'
        )
    else:
        app.display_success(f'Datadog-agent bump PR: {pr_url}')


async def _resolve_agent_base_branch(client: AsyncGitHubClient, target_branch: str) -> tuple[str, str]:
    """Resolve the datadog-agent base branch and tip SHA for the pin PR.

    Targets `target_branch` when it exists on datadog-agent; falls back to
    `DATADOG_AGENT_DEFAULT_BRANCH` when `target_branch` returns 404.
    """
    try:
        base = await client.get_ref(DATADOG_AGENT_OWNER, DATADOG_AGENT_REPO, f'heads/{target_branch}')
    except httpx.HTTPStatusError as e:
        if e.response.status_code != 404:  # noqa: PLR2004
            raise
    else:
        return target_branch, base.data.object.sha

    base = await client.get_ref(DATADOG_AGENT_OWNER, DATADOG_AGENT_REPO, f'heads/{DATADOG_AGENT_DEFAULT_BRANCH}')
    return DATADOG_AGENT_DEFAULT_BRANCH, base.data.object.sha


async def _create_agent_bump_pr(
    app: Application,
    client: AsyncGitHubClient,
    base_branch: str,
    base_sha: str,
    head_branch: str,
    commit_sha: str,
    title: str,
    body: str,
    *,
    draft: bool = False,
) -> str | None:
    """Bump the pin and open the PR through `client`, returning the PR URL (None if already pinned).

    `release.json` is read at `base_sha` (captured by `_resolve_agent_base_branch`), so the source
    blob and the head-branch point share one immutable snapshot even if the base branch moves.
    Failures raise `_AgentBumpPrError` with the recovery instructions the caller displays.
    """
    from ddev.utils.github_async.retry import (
        RETRYABLE_SERVER_STATUSES,
        RetryPolicy,
        any_of,
        on_pre_send_transport_error,
        on_status,
    )

    draft_flag = ' --draft' if draft else ''
    labels = ','.join(DATADOG_AGENT_PR_LABELS)
    gh_command = (
        f'gh pr create --repo {DATADOG_AGENT_OWNER}/{DATADOG_AGENT_REPO}{draft_flag} '
        f'--base {base_branch} --head {head_branch} '
        f'--title {shlex.quote(title)} --body {shlex.quote(body)} --label {shlex.quote(labels)}'
    )

    current = await client.get_content(DATADOG_AGENT_OWNER, DATADOG_AGENT_REPO, RELEASE_JSON_PATH, ref=base_sha)
    content = base64.b64decode(current.data.content).decode('utf-8')
    try:
        new_content = _bump_integrations_core_version(content, commit_sha)
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise _AgentBumpPrError(
            f'`{RELEASE_JSON_PATH}` on `{base_branch}` is not the expected JSON shape: {e}\n'
            f'Open one manually against `{base_branch}` pinning `INTEGRATIONS_CORE_VERSION` to `{commit_sha}`.'
        ) from e
    if new_content is None:
        return None

    try:
        await client.create_ref(DATADOG_AGENT_OWNER, DATADOG_AGENT_REPO, f'refs/heads/{head_branch}', base_sha)
    except httpx.HTTPStatusError as e:
        if e.response.status_code != 422:  # noqa: PLR2004
            raise
        # The head branch is left over from a previous run; reuse it. The pin commit below either
        # lands on it or fails with a 409 when a previous run already committed the pin, which the
        # recovery instructions below cover.
    # GitHub may have applied the commit while reporting the failure, so the recovery must not
    # assume either way.
    with _bump_pr_recovery(
        f'head branch `{head_branch}` was created on datadog-agent, '
        f'but the pin commit for `{commit_sha}` may not have been made on it',
        f'Check `{head_branch}`: if `{RELEASE_JSON_PATH}` there does not pin `{commit_sha}`, '
        f'commit the pin to `{head_branch}` first, then open the PR:\n{gh_command}',
    ):
        await client.create_or_update_file_contents(
            DATADOG_AGENT_OWNER,
            DATADOG_AGENT_REPO,
            RELEASE_JSON_PATH,
            message=title,
            content=base64.b64encode(new_content.encode('utf-8')).decode('ascii'),
            sha=current.data.sha,
            branch=head_branch,
        )
    retry_policy = RetryPolicy(should_retry=any_of(on_pre_send_transport_error, on_status(*RETRYABLE_SERVER_STATUSES)))
    with _bump_pr_recovery(
        f'the pin commit was made on `{head_branch}`, but the PR could not be created',
        f'Open it manually:\n{gh_command}',
    ):
        try:
            pr = await client.create_pull_request(
                DATADOG_AGENT_OWNER,
                DATADOG_AGENT_REPO,
                title=title,
                head=head_branch,
                base=base_branch,
                body=body,
                draft=draft,
                retry=retry_policy,
            )
            pr_number, pr_url = pr.data.number, pr.data.html_url
        except httpx.HTTPStatusError as e:
            # A 422 can be GitHub reporting a duplicate of a retried create whose first attempt
            # actually went through, so resolve it to the existing PR instead of failing.
            if e.response.status_code != 422:  # noqa: PLR2004
                raise
            try:
                pulls = await client.list_pull_requests(
                    DATADOG_AGENT_OWNER, DATADOG_AGENT_REPO, head=f'{DATADOG_AGENT_OWNER}:{head_branch}'
                )
            except httpx.HTTPError:
                raise e from None
            if not pulls.data:
                raise
            pr_number, pr_url = pulls.data[0].number, pulls.data[0].html_url

    try:
        await client.add_labels_to_issue(
            DATADOG_AGENT_OWNER,
            DATADOG_AGENT_REPO,
            pr_number,
            list(DATADOG_AGENT_PR_LABELS),
            retry=retry_policy,
        )
    except (httpx.HTTPError, ValidationError) as e:
        labels = ', '.join(f'`{label}`' for label in DATADOG_AGENT_PR_LABELS)
        app.display_warning(
            f'Created {pr_url}, but could not add labels ({labels}): {e}\nAdd them manually on the PR before merging.'
        )
    return pr_url


def _bump_integrations_core_version(content: str, commit_sha: str) -> str | None:
    """Return `release.json` content with `dependencies.INTEGRATIONS_CORE_VERSION` set to `commit_sha`.

    Returns None when the value is already pinned, whatever the file's formatting: a
    reformatting upstream must not turn the skip into a PR whose only diff is whitespace.
    """
    data = json.loads(content)
    if data['dependencies']['INTEGRATIONS_CORE_VERSION'] == commit_sha:
        return None
    data['dependencies']['INTEGRATIONS_CORE_VERSION'] = commit_sha
    return json.dumps(data, indent=4) + '\n'


def _extract_patch_and_rc(version_tags):
    if not version_tags:
        return 0, 0
    latest = version_tags[0]
    patch = latest.micro
    # latest.pre is None for final releases and a tuple ('rc', <NUM>) for RC.
    rc = latest.pre if latest.pre is None else latest.pre[1]
    return patch, rc
