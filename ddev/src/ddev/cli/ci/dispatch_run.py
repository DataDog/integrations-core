# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Resolve the commit or pull request a Dispatcher invocation tests."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractAsyncContextManager
    from pathlib import Path

    from ddev.cli.application import Application
    from ddev.monitoring import ComponentMonitor
    from ddev.utils.git import ChangedFile
    from ddev.utils.github_async import AsyncGitHubClient
    from ddev.utils.github_async.models import PullRequest, PullRequestRef, PullRequestSimple

    # Opens one instrumented client session. See `resolution_github_client`.
    ResolutionClientFactory = Callable[[], AbstractAsyncContextManager[AsyncGitHubClient]]

RUN_MANIFEST_NAME = 'run.json'
NO_MATCHING_PR_REASON = 'no open pull request matches the requested revision'
MERGE_CONFLICT_REASON = 'the pull request has merge conflicts'

MERGE_COMMIT_REFRESH_ATTEMPTS = 3
MERGE_COMMIT_REFRESH_SECONDS = 2.0


class RunResolutionError(Exception):
    """A run could not be resolved; the message is what the invocation aborts with."""


def resolution_github_client(token: str, *, monitor: ComponentMonitor) -> ResolutionClientFactory:
    """Build the GitHub client factory every resolver uses.

    Every GitHub client the Dispatcher opens is instrumented, so a resolver must take its client
    from here rather than calling `async_github_client` itself: one built in passing has no request
    metrics, no rate-limit logging, and a limiter of its own, which quietly spends the same GitHub
    quota the governor thinks it is managing. `monitor` is required for the same reason — an
    optional one leaves a way to build exactly the client this function exists to prevent.

    A factory rather than a client, because each resolution runs in its own `asyncio.run` and an
    `httpx.AsyncClient` cannot cross event loops. The instrumentation it closes over is built once,
    so every session shares one rate limiter.
    """
    from ddev.cli.ci.tests.github_monitor import GitHubMonitor
    from ddev.monitoring.adapter import ComponentLogAdapter
    from ddev.utils.github_async.defaults import default_github_rate_limiter, log_rate_limit_events
    from ddev.utils.rate_limiting import RateLimitEvent

    client_logger = ComponentLogAdapter(monitor)
    github_monitor = GitHubMonitor(monitor)
    log_event = log_rate_limit_events(client_logger)

    def on_rate_limit_event(event: RateLimitEvent) -> None:
        log_event(event)
        github_monitor.rate_limit_event(event)

    rate_limiter = default_github_rate_limiter(on_event=on_rate_limit_event)

    def open_client() -> AbstractAsyncContextManager[AsyncGitHubClient]:
        from ddev.utils.github_async import async_github_client

        return async_github_client(
            token=token, logger=client_logger, observer=github_monitor, rate_limiter=rate_limiter
        )

    return open_client


@contextmanager
def resolution_failures(*, description: str, not_found: str | None = None) -> Iterator[None]:
    """Map everything a resolver's API session can fail with onto `RunResolutionError`.

    `description` prefixes the generic failures; `not_found` replaces it for a 404, for a resolver
    that can say something more useful than "could not read" when the thing simply is not there.
    A `RunResolutionError` raised inside the session already says what went wrong, so it passes
    through rather than being wrapped in a second message.
    """
    import httpx

    from ddev.cli.ci.tests.changes import ChangeResolutionError
    from ddev.utils.github_errors import GitHubAuthenticationError

    try:
        yield
    except RunResolutionError:
        raise
    except (GitHubAuthenticationError, ChangeResolutionError) as error:
        raise RunResolutionError(str(error)) from error
    # Checked before `HTTPError`, which it subclasses.
    except httpx.HTTPStatusError as error:
        if not_found is not None and error.response.status_code == httpx.codes.NOT_FOUND:
            raise RunResolutionError(not_found) from error
        raise RunResolutionError(f'{description}: {error}') from error
    except (httpx.HTTPError, ValidationError) as error:
        raise RunResolutionError(f'{description}: {error}') from error


@dataclass(frozen=True)
class PullRequestResolver:
    """A validated PR number or complete head identity, with optional matching constraints."""

    owner: str
    repo: str
    number: int | None = None
    head_repo: str | None = None
    head_branch: str | None = None
    head_sha: str | None = None
    base_branch: str | None = None

    async def resolve(self, client: AsyncGitHubClient) -> PullRequest | None:
        """Return the matching open PR, with a merge commit unless it conflicts, or `None` if no PR matches."""
        from ddev.cli.ci.tests.changes import ChangeResolutionError
        from ddev.utils.github_async import PaginationData

        number = self.number
        if number is None:
            assert self.head_repo is not None and self.head_branch is not None and self.head_sha is not None, (
                'PR lookup requires a number or complete head identity.'
            )
            head_owner = self.head_repo.partition('/')[0]
            response = await client.list_pull_requests(
                self.owner, self.repo, state='open', head=f'{head_owner}:{self.head_branch}', base=self.base_branch
            )
            if PaginationData.from_header(response.headers.get('link')).next is not None:
                raise ChangeResolutionError(
                    'Pull request lookup returned more than one page. '
                    'Pass `--pr` with `--pr-head-sha` to identify the pull request.'
                )
            matches = [pull for pull in response.data if self._matches(pull)]
            if not matches:
                return None
            if len(matches) > 1:
                listed = '\n'.join(pull.html_url for pull in sorted(matches, key=lambda pull: pull.number))
                raise ChangeResolutionError(
                    f'Cannot run tests: {len(matches)} open pull requests were found for the commit that '
                    f'triggered this workflow ({self.head_sha}):\n{listed}\n'
                    'A single open pull request is required to run tests.'
                )
            number = matches[0].number

        pull = (await client.get_pull_request(self.owner, self.repo, number)).data
        if pull.head is None or pull.base is None:
            raise ChangeResolutionError(f'Pull request {pull.number} reports no branch references.')
        if not self._matches(pull):
            return None
        if pull.mergeable is not False and pull.merge_commit_sha is None:
            pull = await self._await_merge_commit(client, pull)
        return pull

    async def _await_merge_commit(self, client: AsyncGitHubClient, resolved: PullRequest) -> PullRequest:
        """Wait briefly for GitHub to publish a synthetic merge commit or report a conflict."""
        import asyncio

        from ddev.cli.ci.tests.changes import ChangeResolutionError

        head, base = resolved.head, resolved.base
        assert head is not None and base is not None, 'Resolved PRs have branch references.'
        for _ in range(MERGE_COMMIT_REFRESH_ATTEMPTS):
            await asyncio.sleep(MERGE_COMMIT_REFRESH_SECONDS)
            pull = (await client.get_pull_request(self.owner, self.repo, resolved.number)).data
            if not self._matches(pull) or pull.head != head or pull.base != base:
                raise ChangeResolutionError(
                    f'Pull request {resolved.number} changed while its merge commit was awaited.'
                )
            if pull.mergeable is False or pull.merge_commit_sha is not None:
                return pull

        raise ChangeResolutionError(
            f'Pull request {resolved.number} reports no merge commit. GitHub may still be computing it, '
            'or the pull request may not be mergeable.'
        )

    def _matches(self, pull: PullRequestSimple) -> bool:
        from ddev.utils.github_async.models import PullRequestState

        if pull.state is not PullRequestState.OPEN or pull.head is None or pull.base is None:
            return False
        if self.head_sha is not None and not pull.head.sha.startswith(self.head_sha):
            return False
        if self.head_repo is not None and (
            pull.head.repo is None or pull.head.repo.full_name.casefold() != self.head_repo.casefold()
        ):
            return False
        if self.head_branch is not None and pull.head.ref != self.head_branch:
            return False
        return self.base_branch is None or pull.base.ref == self.base_branch


@dataclass(frozen=True)
class NoOpRun:
    reason: str


class ResolvedRun(BaseModel):
    """What the run is testing. The changes are not part of it: they are read from the checked-out
    `checkout_sha`, which is immutable, so a later invocation computes the same diff. Doubles as
    the manifest schema; bump `schema_version` whenever a field changes meaning.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    schema_version: Literal[4] = 4
    repository: str
    checkout_sha: str
    head_sha: str
    # Exactly one of these identifies the ref the results belong to. A run started from a release
    # tag has no branch to attribute to, and inventing one would file its results under a branch
    # that does not exist, so it carries the tag instead.
    head_branch: str | None = None
    head_tag: str | None = None
    all_targets: bool
    pr_number: int | None = None
    base_branch: str | None = None
    base_sha: str | None = None
    is_fork: bool = False
    # Explicit targets replace the selection; exclusions filter whichever selection applies.
    targets: tuple[str, ...] = ()
    exclude_targets: tuple[str, ...] = ()
    # What the run was started for, such as `pr`, `master` or `nightly`. It tells apart runs on one commit.
    context: str = 'master'

    @model_validator(mode='after')
    def check_head_ref(self) -> ResolvedRun:
        if (self.head_branch is None) == (self.head_tag is None):
            raise ValueError('exactly one of head_branch and head_tag must be set')
        return self

    @property
    def owner(self) -> str:
        return self.repository.partition('/')[0]

    @property
    def repo(self) -> str:
        return self.repository.partition('/')[2]

    @property
    def concurrency_key(self) -> str:
        """New PR revisions must cancel old batches, so they key on the PR, not the merge SHA.

        Other runs key on their context too, so a nightly run and a master push on one commit do not
        cancel each other.
        """
        return f'pr-{self.pr_number}' if self.pr_number is not None else f'{self.context}-{self.head_sha}'


def write_run_manifest(base_path: Path, *, run: ResolvedRun) -> None:
    """Write the resolved run's manifest as machine-readable JSON under its output directory.

    Written before planning, so the manifest exists for `--resolve-only` runs, dry runs, and runs
    whose plan turns out empty. A pull request that no longer matches or has merge conflicts
    resolves no run and produces no manifest.
    """
    base_path.mkdir(parents=True, exist_ok=True)
    (base_path / RUN_MANIFEST_NAME).write_text(f'{run.model_dump_json(indent=2)}\n', encoding='utf-8')


def load_run_manifest(path: Path, *, repository: str) -> ResolvedRun:
    """Read a run resolved by an earlier invocation, raising `RunResolutionError` if unusable."""
    try:
        # Pass bytes so Pydantic reports encoding problems as validation errors.
        run = ResolvedRun.model_validate_json(path.read_bytes())
    except OSError as error:
        raise RunResolutionError(f'Could not read run manifest {path}: {error}') from error
    except ValidationError as error:
        raise RunResolutionError(f'Run manifest {path} is not a valid run: {error}') from error

    if run.repository.casefold() != repository.casefold():
        raise RunResolutionError(f'Run manifest {path} describes repository {run.repository}, not {repository}.')

    return run


def run_context(context: str | None = None, *, is_pr: bool) -> str:
    if is_pr:
        return 'pr'
    return 'master' if context is None else context


def resolve_run(
    app: Application,
    *,
    repository: str,
    pr_resolver: PullRequestResolver | None,
    commit: str | None,
    github_client: ResolutionClientFactory,
    all_targets: bool,
    targets: tuple[str, ...] = (),
    exclude_targets: tuple[str, ...] = (),
    head_tag: str | None = None,
    context: str = 'master',
    monitor: ComponentMonitor | None = None,
) -> ResolvedRun | NoOpRun:
    """Resolve what to test, or report why there is nothing to test.

    A pull request run's context is always `pr`, whatever *context* says.

    `head_tag` names the release tag to test, and is the whole selection: the commit is read from
    the tag rather than supplied alongside it, so the two cannot disagree about what is being
    tested. Supplying it replaces branch attribution entirely.
    """
    if pr_resolver is not None:
        return resolve_pull_request_run(
            app,
            repository=repository,
            resolver=pr_resolver,
            github_client=github_client,
            all_targets=all_targets,
            exclude_targets=exclude_targets,
            monitor=monitor,
        )

    if head_tag is not None:
        return resolve_tag_run(
            repository=repository,
            tag=head_tag,
            github_client=github_client,
            all_targets=all_targets,
            targets=targets,
            exclude_targets=exclude_targets,
            context=context,
            monitor=monitor,
        )

    head_branch = app.repo.git.current_branch()
    if monitor is not None:
        monitor.logger.info('Resolving tested revision', checkout_sha=commit, head_branch=head_branch)
    tested_commit = commit or app.repo.git.latest_commit().sha
    run = ResolvedRun(
        repository=repository,
        checkout_sha=tested_commit,
        head_sha=tested_commit,
        head_branch=head_branch,
        head_tag=head_tag,
        all_targets=all_targets,
        targets=targets,
        exclude_targets=exclude_targets,
        context=context,
    )
    if monitor is not None:
        monitor.logger.info(
            'Tested revision resolved',
            checkout_sha=run.checkout_sha,
            head_sha=run.head_sha,
            head_branch=run.head_branch,
        )
    return run


def resolve_tag_run(
    *,
    repository: str,
    tag: str,
    github_client: ResolutionClientFactory,
    all_targets: bool,
    targets: tuple[str, ...] = (),
    exclude_targets: tuple[str, ...] = (),
    context: str = 'master',
    monitor: ComponentMonitor | None = None,
) -> ResolvedRun:
    """Read the commit a release tag points at, and test that.

    Release tags are annotated, so the reference points at a tag object rather than at a commit and
    has to be followed one step further. A lightweight tag points straight at its commit and needs
    no second call, so both are handled rather than only the shape we publish today.

    Nothing here verifies the checkout: `validate_checkout` already refuses a tree that is not the
    run's `checkout_sha`, which also covers a tag that moved after the workflow checked it out.
    """
    import asyncio

    owner, _, repo = repository.partition('/')
    if monitor is not None:
        monitor.logger.info('Resolving tested revision', head_tag=tag, all_targets=all_targets)

    async def resolve() -> str:
        async with github_client() as client:
            reference = (await client.get_ref(owner, repo, f'tags/{tag}')).data
            if reference.object.type == 'commit':
                return reference.object.sha
            if reference.object.type != 'tag':
                raise RunResolutionError(
                    f'Tag {tag} points at a {reference.object.type}, which is not a commit to test.'
                )
            # An annotated tag wraps its commit; one tag object wrapping another is not something
            # git produces for a release, so a second indirection is treated as unusable.
            tag_object = (await client.get_tag(owner, repo, reference.object.sha)).data
            if tag_object.object.type != 'commit':
                raise RunResolutionError(f'Tag {tag} wraps a {tag_object.object.type}, which is not a commit to test.')
            return tag_object.object.sha

    with resolution_failures(
        description=f'Could not read tag {tag}', not_found=f'Tag {tag} does not exist in {repository}.'
    ):
        tested_commit = asyncio.run(resolve())

    run = ResolvedRun(
        repository=repository,
        checkout_sha=tested_commit,
        head_sha=tested_commit,
        head_tag=tag,
        all_targets=all_targets,
        targets=targets,
        exclude_targets=exclude_targets,
        context=context,
    )
    if monitor is not None:
        monitor.logger.info(
            'Tested revision resolved',
            checkout_sha=run.checkout_sha,
            head_sha=run.head_sha,
            head_tag=run.head_tag,
        )
    return run


def changes_for_run(
    app: Application, *, run: ResolvedRun, monitor: ComponentMonitor | None = None
) -> list[ChangedFile] | None:
    """The files the run is responsible for; `None` when the run names its targets instead."""
    validate_checkout(app, run=run)
    if run.all_targets or run.targets:
        return None

    from ddev.cli.ci.tests.changes import ChangeResolutionError, changes_in_commit

    try:
        changed_files = changes_in_commit(app.repo.git, run.checkout_sha)
    except ChangeResolutionError as error:
        raise RunResolutionError(str(error)) from error

    if monitor is not None:
        monitor.logger.info('Test changes resolved', changed_file_count=len(changed_files))
    return changed_files


def validate_checkout(app: Application, *, run: ResolvedRun) -> None:
    """Require the resolved checkout and, for a PR, a merge built from its resolved head."""
    checked_out = app.repo.git.latest_commit().sha
    if checked_out != run.checkout_sha:
        raise RunResolutionError(f'The checkout is {checked_out}, not the run\'s commit {run.checkout_sha}.')

    if run.pr_number is None:
        return

    try:
        head_parent = app.repo.git.capture('rev-parse', f'{run.checkout_sha}^2').strip()
    except OSError as error:
        raise RunResolutionError(
            f'{run.checkout_sha} is not a merge commit this repository holds: {error}\n'
            'The checkout needs the merge and its parents, which `fetch-depth: 2` provides.'
        ) from error

    if head_parent != run.head_sha:
        raise RunResolutionError(f'The merge {run.checkout_sha} carries PR head {head_parent}, not {run.head_sha}.')


def head_is_fork(head: PullRequestRef, *, owner: str, repo: str) -> bool:
    """Whether a pull request's head branch lives outside the repository being tested.

    A deleted head repository reads as a fork: the value decides whether credentials are withheld, so
    the unknown case is the restrictive one.
    """
    if head.repo is None:
        return True
    return head.repo.full_name.casefold() != f"{owner}/{repo}".casefold()


def resolve_pull_request_run(
    app: Application,
    *,
    repository: str,
    resolver: PullRequestResolver,
    github_client: ResolutionClientFactory,
    all_targets: bool,
    exclude_targets: tuple[str, ...] = (),
    monitor: ComponentMonitor | None = None,
) -> ResolvedRun | NoOpRun:
    """Read the pull request from the API, in one client session."""
    import asyncio

    if monitor is not None:
        monitor.logger.info('Resolving pull request', pr_number=resolver.number, all_targets=all_targets)

    async def resolve() -> ResolvedRun | NoOpRun:
        async with github_client() as client:
            pull = await resolver.resolve(client)
            if pull is None or pull.mergeable is False:
                reason = NO_MATCHING_PR_REASON if pull is None else MERGE_CONFLICT_REASON
                if monitor is not None:
                    monitor.logger.info('Nothing to test', reason=reason)
                app.display_info(f'{reason.capitalize()}, so there is nothing to test.')
                return NoOpRun(reason)
            assert pull.head is not None and pull.base is not None, 'Resolved PRs have branch references.'
            assert pull.merge_commit_sha is not None, 'Resolved PRs have a merge commit.'

            run = ResolvedRun(
                repository=repository,
                checkout_sha=pull.merge_commit_sha,
                head_sha=pull.head.sha,
                head_branch=pull.head.ref,
                all_targets=all_targets,
                pr_number=pull.number,
                base_branch=pull.base.ref,
                base_sha=pull.base.sha,
                is_fork=head_is_fork(pull.head, owner=resolver.owner, repo=resolver.repo),
                exclude_targets=exclude_targets,
                context=run_context(is_pr=True),
            )
            if monitor is not None:
                monitor.logger.info(
                    'Pull request resolved',
                    checkout_sha=run.checkout_sha,
                    head_sha=run.head_sha,
                    head_branch=run.head_branch,
                    base_sha=run.base_sha,
                    base_branch=run.base_branch,
                    pr_number=run.pr_number,
                    is_fork=run.is_fork,
                )
            return run

    with resolution_failures(description='Could not read the pull request to test'):
        return asyncio.run(resolve())
