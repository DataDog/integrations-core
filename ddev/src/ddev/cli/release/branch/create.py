# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

import click
from httpx import HTTPError, HTTPStatusError, ReadError, ReadTimeout, RemoteProtocolError
from packaging.version import Version

from ddev.utils.github_errors import GitHubAuthenticationError

from .build_agent import BUILD_AGENT_YAML_PATH, ensure_build_agent_yaml_updated

if TYPE_CHECKING:
    from ddev.cli.application import Application
    from ddev.utils.github_async.models import PullRequest

BRANCH_NAME_PATTERN = r"^\d+\.\d+\.x$"
BRANCH_NAME_REGEX = re.compile(BRANCH_NAME_PATTERN)
GITHUB_LABEL_COLOR = '5319e7'
# The milestone bump only touches release.json, so it never needs QA.
MILESTONE_PR_LABELS: Final = ['qa/skip-qa']


@click.command
@click.pass_obj
@click.argument('branch_name', required=False)
def create(app: Application, branch_name: str | None):
    r"""
    Create a branch for a release of the Agent.

    BRANCH_NAME should match this pattern:
    ^\d+\.\d+\.x$`, for example `7.52.x`.

    If BRANCH_NAME is not provided, the command will suggest the next version based on existing branches.

    This command will also create the `backport/<BRANCH_NAME>` label in GitHub for this release branch.
    """

    if branch_name is None:
        branch_name = click.prompt(
            'What branch name should we create? (hit ENTER to accept suggestion)',
            type=str,
            default=suggest_next_branch(app),
        )
    assert branch_name is not None

    if not BRANCH_NAME_REGEX.match(branch_name):
        app.abort(f'Invalid branch name: {branch_name}. Branch name must match the pattern {BRANCH_NAME_PATTERN}')

    if not click.confirm(f'Create and push release branch: {branch_name}?'):
        app.abort('Did not get confirmation, aborting. Did not create or push the branch.')

    app.display_waiting("Checking out the master branch...")
    app.repo.git.run('checkout', 'master')
    app.display_success("Done.")

    app.display_waiting("Updating the master branch...")
    app.repo.git.run('pull', 'origin', 'master')
    app.display_success("Done.")

    app.display_waiting(f"Creating the release branch `{branch_name}`...")
    app.repo.git.run('checkout', '-B', branch_name)
    app.display_success("Done.")

    app.display_waiting("Checking and updating the .gitlab/build_agent.yaml file...")
    yaml_updated = ensure_build_agent_yaml_updated(app, branch_name)
    app.display_success("Done.")

    if yaml_updated:
        app.display_waiting("Adding and committing the changes...")
        app.repo.git.run('add', '.gitlab/build_agent.yaml')
        app.repo.git.run('commit', '-m', f"Update build_agent.yaml to use agent branch: {branch_name}")
        app.display_success("Done.")

    app.display_waiting(f"Pushing the release branch `{branch_name}`...")
    app.repo.git.run('push', 'origin', branch_name)
    app.display_success("Done.")

    app.display_waiting(f"Creating the `backport/{branch_name}` label on GitHub...")
    app.github.create_label(f'backport/{branch_name}', GITHUB_LABEL_COLOR)
    app.display_success("Done.")

    bump_milestone(app, branch_name)

    app.display_success("All done.")


def bump_milestone(app: Application, branch_name: str) -> None:
    next_milestone = compute_next_milestone(branch_name)

    app.display_waiting(f"Creating the `{next_milestone}` milestone on GitHub...")
    try:
        app.github.create_milestone(next_milestone)
        app.display_success("Done.")
    except HTTPStatusError as e:
        if e.response.status_code == 422:  # noqa: PLR2004
            app.display_warning(f"Milestone `{next_milestone}` already exists, skipping creation.")
        else:
            raise

    bump_branch = f'release/bump-milestone-{next_milestone}'

    try:
        app.display_waiting(f"Updating release.json with new milestone `{next_milestone}`...")
        app.repo.git.run('fetch', 'origin', 'master')
        app.repo.git.run('checkout', '-B', bump_branch, 'origin/master')
        # Force-restore build_agent.yaml from origin/master so any prior in-process edit on the release
        # branch cannot leak into the milestone-bump commit (root cause of the leak on PR #23977).
        app.repo.git.run('checkout', 'origin/master', '--', BUILD_AGENT_YAML_PATH)
        update_release_json(app.repo.path / 'release.json', next_milestone)
        app.repo.git.run('add', 'release.json')
        app.repo.git.run('commit', '-m', f'Update current_milestone to {next_milestone}')
        app.display_success("Done.")

        app.display_waiting(f"Pushing the `{bump_branch}` branch...")
        app.repo.git.run('push', 'origin', bump_branch)
        app.display_success("Done.")
    except OSError as e:
        app.display_warning(
            f'Milestone branch update failed ({e}). You can push it manually with: git push origin {bump_branch}'
        )
        return
    finally:
        try:
            app.repo.git.run('checkout', 'master')
        except OSError:
            app.display_warning('Failed to checkout master. You may need to run: git checkout master')

    from pydantic import ValidationError

    # These are raised after the request reached GitHub, so the pull request may exist although the call failed.
    # Connection errors raised before sending fall through to `HTTPError`: nothing was created.
    maybe_created_errors = (
        ReadError,
        ReadTimeout,
        RemoteProtocolError,
        ValidationError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    )

    app.display_waiting("Creating a pull request...")
    try:
        pr, label_error = create_and_label_milestone_pr(
            app,
            title=f'Update current_milestone to {next_milestone}',
            head=bump_branch,
            body=milestone_pr_body(app, next_milestone, branch_name),
        )
    except GitHubAuthenticationError:
        app.display_warning(
            f'Failed to create the pull request. Please create one manually from `{bump_branch}` to `master`.'
        )
        raise
    except maybe_created_errors as e:
        app.display_warning(
            f'Could not confirm the pull request was created ({summarize_error(app, e)}). Check whether a pull '
            f'request from `{bump_branch}` already exists, otherwise create one manually from `{bump_branch}` to '
            '`master`.'
        )
        return
    except HTTPError as e:
        app.display_warning(
            f'Failed to create the pull request ({e}). Please create one manually from `{bump_branch}` to `master`.'
        )
        return

    app.display_success(f'Pull request created: {pr.html_url}')
    labels = ', '.join(f'`{label}`' for label in MILESTONE_PR_LABELS)
    if label_error is None:
        app.display_success(f'Added {labels} to the pull request.')
    else:
        app.display_warning(
            f'Failed to add {labels} to {pr.html_url} ({summarize_error(app, label_error)}). '
            'Please add the labels manually.'
        )


def summarize_error(app: Application, error: Exception) -> str:
    """Keep a warning on one line: pydantic's multi-line report goes to debug output instead."""
    from pydantic import ValidationError

    if isinstance(error, ValidationError):
        app.display_debug(str(error))
        return f'{error.error_count()} validation error(s) in the GitHub response'
    return str(error)


def create_and_label_milestone_pr(
    app: Application, title: str, head: str, body: str
) -> tuple[PullRequest, Exception | None]:
    """Create the milestone bump PR and label it in a single GitHub session.

    Returns the pull request and the labeling error, if any. Errors raised while creating the pull request
    propagate. The labeling error is returned instead of raised because the pull request already exists at that point,
    so even an authentication failure is downgraded to a warning, unlike during creation.
    """
    import asyncio

    from pydantic import ValidationError

    from ddev.utils.github_async import async_github_client

    async def create_and_label() -> tuple[PullRequest, Exception | None]:
        async with async_github_client(token=app.config.github.token) as client:
            response = await client.create_pull_request(
                app.repo.github_owner, app.repo.full_name, title=title, head=head, base='master', body=body
            )
            pr = response.data
            try:
                await client.add_labels_to_issue(
                    app.repo.github_owner, app.repo.full_name, pr.number, MILESTONE_PR_LABELS
                )
            except (HTTPError, ValidationError, json.JSONDecodeError, UnicodeDecodeError) as e:
                return pr, e
            return pr, None

    return asyncio.run(create_and_label())


def milestone_pr_body(app: Application, milestone: str, branch_name: str) -> str:
    """Fill the PR template, keeping its checklist unticked for the human author."""
    template = (app.repo.path / '.github' / 'PULL_REQUEST_TEMPLATE.md').read_text()
    checklist = template[template.index('## Checklist before requesting review') :]
    return (
        f'## What does this PR do?\n\nUpdates `current_milestone` in `release.json` to `{milestone}`.\n\n'
        f'## Motivation\n\nThe `{branch_name}` release branch has been cut, so master now targets the '
        f'`{milestone}` milestone.\n\n{checklist}'
    )


def compute_next_milestone(branch_name: str) -> str:
    version = Version(branch_name.replace('.x', '.0'))
    return f'{version.major}.{version.minor + 1}.0'


def update_release_json(path: Path, milestone: str) -> None:
    data = json.loads(path.read_text()) if path.exists() else {}
    data['current_milestone'] = milestone
    path.write_text(f"{json.dumps(data, indent='\t')}\n")


def suggest_next_branch(app: Application) -> str:
    app.display_waiting("Fetching remote branches...")
    app.repo.git.run('fetch', 'origin')

    output = app.repo.git.capture('branch', '-r', '--sort=-version:refname', '--list', 'origin/7.*.x')
    branches = [line.strip().replace('origin/', '') for line in output.splitlines() if line.strip()]
    valid_branches = [b for b in branches if BRANCH_NAME_REGEX.match(b)]

    if not valid_branches:
        return '7.0.x'

    major = Version(valid_branches[0].replace('.x', '.0')).major
    minors = sorted(Version(b.replace('.x', '.0')).minor for b in valid_branches)

    for i in range(len(minors) - 1):
        if minors[i + 1] - minors[i] > 1:
            missing = minors[i] + 1
            suggestion = f'{major}.{missing}.x'
            app.display_warning(
                f'Gap detected: {major}.{minors[i]}.x is followed by {major}.{minors[i + 1]}.x. '
                f'Suggesting {suggestion} to fill the gap.'
            )
            return suggestion

    return f'{major}.{minors[-1] + 1}.x'
