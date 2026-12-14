# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""The fake async client, recording every call and serving canned responses.

The package docstring in `__init__.py` holds the quick reference for using it in a test.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from copy import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Self

import httpx

from ddev.utils.github_async import COMMENT_BODY_LIMIT, GitHubResponse
from ddev.utils.github_async.models import (
    ArtifactsList,
    CheckRun,
    CheckRunConclusion,
    CheckRunStatus,
    CombinedCommitStatus,
    CommitStatus,
    CommitStatusState,
    FileCommit,
    FileContent,
    GitReference,
    GitTag,
    IssueComment,
    Label,
    PullRequest,
    PullRequestFile,
    PullRequestReviewComment,
    WorkflowJobsList,
    WorkflowRun,
    WorkflowRunsList,
)
from ddev.utils.github_async.retry import SAFE_RETRY, RetryPolicy
from ddev.utils.github_errors import GitHubBodyTooLongError, github_body_too_long_message
from ddev.utils.rate_limiting import InstrumentedAsyncLimiter, RelaxedRateLimits

from .factories import (
    make_artifacts_list,
    make_check_run,
    make_combined_commit_status,
    make_commit_status,
    make_file_commit,
    make_file_content,
    make_git_reference,
    make_git_tag,
    make_issue_comment,
    make_pull_request,
    make_pull_request_review_comment,
    make_response,
    make_workflow_dispatch_result,
    make_workflow_jobs_list,
    make_workflow_run,
    make_workflow_runs_list,
)

# Stable URL baked into the default `create_workflow_dispatch` response. Exported so tests
# that assert on the URL can reference the helper rather than duplicating the literal.
DEFAULT_DISPATCH_HTML_URL = 'https://github.com/test/repo/actions/runs/1'

# Id returned by the default `create_issue_comment` / `update_issue_comment` responses. Exported so
# tests can assert the run reporter edits the comment it created rather than duplicating the literal.
DEFAULT_COMMENT_ID = 4242


def _ensure_body_fits(body: str):
    """Mirror the real client's pre-flight length guard.

    Without it a test could pass a body the real client would never send and still report success.
    """
    size = len(body.encode('utf-8'))
    if size > COMMENT_BODY_LIMIT:
        raise GitHubBodyTooLongError.from_measurement(size, limit=COMMENT_BODY_LIMIT)


def _as_client_would_raise(error: BaseException) -> BaseException:
    """Convert a mocked HTTP error the way `AsyncGitHubClient._request` would.

    A test registering a plain 422 describes what GitHub returns, not what a caller receives, so the
    fake converts it the same way -- otherwise tests assert a shape no caller can ever see.
    """
    if (
        isinstance(error, httpx.HTTPStatusError)
        and (message := github_body_too_long_message(error.response)) is not None
    ):
        return GitHubBodyTooLongError.from_response(message, limit=COMMENT_BODY_LIMIT)
    return error


@dataclass
class RecordedRequest:
    """A single recorded call to the fake client."""

    method: str
    kwargs: dict[str, Any] = field(default_factory=dict)


@dataclass
class _MockEntry:
    """A single registered response. The bucket it lives in (`_oneshot_mocks` vs `_sticky_mocks`)
    determines whether it is consumed on use; that distinction is structural and not stored here.
    """

    response: Any
    match_kwargs: dict[str, Any]


def _default_response_factories() -> dict[str, Callable[[], Any]]:
    """Built-in default responses used when no `mock_response` matches a call."""
    return {
        'create_pull_request': lambda: make_response(make_pull_request(number=1)),
        'add_labels_to_issue': lambda: make_response([]),
        # Cancelling returns nothing, and a run already terminal is the outcome asked for.
        'cancel_workflow_run': lambda: None,
        'enter_shutdown_mode': lambda: None,
        'create_issue_comment': lambda: make_response(make_issue_comment(id=DEFAULT_COMMENT_ID)),
        'create_pr_review_comment': lambda: make_response(make_pull_request_review_comment()),
        'update_issue_comment': lambda: make_response(make_issue_comment(id=DEFAULT_COMMENT_ID)),
        # Default to a PR with no existing Dispatcher comment, so the run reporter creates one.
        'list_issue_comments': lambda: make_response([]),
        # Default to "PR not found" so tests that don't care about PR lookup auto-fall-through
        # to commit resolution. Tests that need a specific PR register their own mock_response.
        'get_pull_request': lambda: httpx.HTTPStatusError(
            'Not Found',
            request=httpx.Request('GET', 'https://api.github.com/'),
            response=httpx.Response(404),
        ),
        # Default to "no existing PRs" so the --from-pr idempotency check does not skip a base
        # unless a test explicitly registers an existing backport PR.
        'list_pull_requests': lambda: make_response([]),
        # An empty page; tests that need changed files register their own list of PullRequestFile.
        'list_pull_request_files': lambda: make_response([]),
        # Default to "this commit belongs to no open pull request", the same shape a closed one gives.
        'list_commit_pulls': lambda: make_response([]),
        'create_workflow_dispatch': lambda: make_response(
            make_workflow_dispatch_result(workflow_run_id=123, html_url=DEFAULT_DISPATCH_HTML_URL)
        ),
        # Default to a completed/successful run so happy-path tests don't have to register one.
        'get_workflow_run': lambda: make_response(make_workflow_run()),
        'list_workflow_runs': lambda: make_response(make_workflow_runs_list()),
        'get_combined_commit_status': lambda: make_response(make_combined_commit_status()),
        'create_commit_status': lambda: make_response(make_commit_status()),
        'create_check_run': lambda: make_response(make_check_run(status=CheckRunStatus.IN_PROGRESS)),
        'update_check_run': lambda: make_response(make_check_run()),
        # An empty page; tests that need artifacts register their own ArtifactsList.
        'list_workflow_run_artifacts': lambda: make_response(make_artifacts_list()),
        # An empty page; tests that need jobs register their own WorkflowJobsList.
        'list_workflow_jobs': lambda: make_response(make_workflow_jobs_list()),
        # Download is a side-effecting no-op by default; per-URL failures are registered explicitly.
        'download_artifact': lambda: None,
        # Git data / contents defaults. Tests that care about specific values register their own.
        'get_ref': lambda: make_response(make_git_reference()),
        'get_tag': lambda: make_response(make_git_tag()),
        'create_ref': lambda: make_response(make_git_reference(ref='refs/heads/feature')),
        'get_content': lambda: make_response(make_file_content()),
        'create_or_update_file_contents': lambda: make_response(make_file_commit()),
    }


class FakeAsyncGitHubClient:
    """Test double for AsyncGitHubClient that records calls and serves canned responses.

    Mock responses are registered via `mock_response`. Each call to a mirrored API method
    consults, in order:

    1. The one-shot queue for that method (FIFO, first match wins, consumed on use).
    2. The sticky-mock list for that method (most-recent registration wins).
    3. A built-in default response (see `_default_response_factories`).

    Exceptions registered as responses are raised. Plain data values are auto-wrapped in
    `GitHubResponse(data=value, headers={})`. Full `GitHubResponse` instances pass through.
    """

    def __init__(self, *, safe_retry_policy: RetryPolicy = SAFE_RETRY) -> None:
        self.safe_retry_policy = safe_retry_policy
        self.requests: list[RecordedRequest] = []
        self._oneshot_mocks: dict[str, list[_MockEntry]] = {}
        self._sticky_mocks: dict[str, list[_MockEntry]] = {}
        self._default_response_factories: dict[str, Callable[[], Any]] = _default_response_factories()

    # ------------------------------------------------------------------
    # Mock registration
    # ------------------------------------------------------------------

    def mock_response(
        self,
        method: str,
        response: Any,
        /,
        *,
        once: bool = False,
        **match_kwargs: Any,
    ) -> None:
        """Register *response* to be returned by *method*.

        Args:
            method: Name of the client method to stub (e.g. ``'create_pull_request'``).
            response: What to return. Behavior depends on its type:
                - ``BaseException`` instance -> raised when the call is made.
                - ``GitHubResponse`` instance -> returned as-is.
                - Anything else (including ``None``) -> wrapped in
                  ``GitHubResponse(data=response, headers={})``.
            once: When True, this response is consumed by the first matching call
                (FIFO across all one-shots registered for the method). Otherwise the
                response is sticky and fires on every matching call until a more
                recent sticky registration shadows it.
            **match_kwargs: Optional key/value pairs that the call's recorded kwargs
                must contain (partial match). With no kwargs, the response matches any
                call to *method*.
        """
        entry = _MockEntry(response=response, match_kwargs=match_kwargs)
        bucket = self._oneshot_mocks if once else self._sticky_mocks
        bucket.setdefault(method, []).append(entry)

    # ------------------------------------------------------------------
    # Mirrored API surface
    # ------------------------------------------------------------------

    async def get_pull_request(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[PullRequest]:
        return self._call(
            'get_pull_request',
            owner=owner,
            repo=repo,
            pull_number=pull_number,
            timeout=timeout,
        )

    async def list_pull_requests(
        self,
        owner: str,
        repo: str,
        state: Literal['open', 'closed', 'all'] = 'open',
        head: str | None = None,
        base: str | None = None,
        per_page: int = 100,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[list[PullRequest]]:
        return self._call(
            'list_pull_requests',
            owner=owner,
            repo=repo,
            state=state,
            head=head,
            base=base,
            per_page=per_page,
            timeout=timeout,
        )

    async def create_pull_request(
        self,
        owner: str,
        repo: str,
        title: str,
        head: str,
        base: str,
        body: str = '',
        draft: bool = False,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[PullRequest]:
        return self._call(
            'create_pull_request',
            owner=owner,
            repo=repo,
            title=title,
            head=head,
            base=base,
            body=body,
            draft=draft,
            timeout=timeout,
            retry=retry,
        )

    async def create_issue_comment(
        self,
        owner: str,
        repo: str,
        issue_number: int,
        body: str,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[IssueComment]:
        _ensure_body_fits(body)
        return self._call(
            'create_issue_comment',
            owner=owner,
            repo=repo,
            issue_number=issue_number,
            body=body,
            timeout=timeout,
        )

    async def create_pr_review_comment(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        body: str,
        commit_id: str,
        path: str,
        position: int | None = None,
        line: int | None = None,
        side: Literal['LEFT', 'RIGHT'] | None = None,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[PullRequestReviewComment]:
        return self._call(
            'create_pr_review_comment',
            owner=owner,
            repo=repo,
            pull_number=pull_number,
            body=body,
            commit_id=commit_id,
            path=path,
            position=position,
            line=line,
            side=side,
            timeout=timeout,
        )

    async def update_issue_comment(
        self,
        owner: str,
        repo: str,
        comment_id: int,
        body: str,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[IssueComment]:
        _ensure_body_fits(body)
        return self._call(
            'update_issue_comment',
            owner=owner,
            repo=repo,
            comment_id=comment_id,
            body=body,
            timeout=timeout,
        )

    async def list_issue_comments(
        self,
        owner: str,
        repo: str,
        issue_number: int,
        per_page: int = 100,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> AsyncIterator[GitHubResponse[list[IssueComment]]]:
        """Async-generator mirror.

        A page is itself a list of comments, so pages are registered explicitly: one `GitHubResponse`
        for one page, a list of them for several. See `comment_page` in `tests.cli.ci.tests.helpers`.
        """
        self._record(
            'list_issue_comments',
            owner=owner,
            repo=repo,
            issue_number=issue_number,
            per_page=per_page,
            timeout=timeout,
        )
        response = self._resolve_response(
            'list_issue_comments',
            {'owner': owner, 'repo': repo, 'issue_number': issue_number, 'per_page': per_page, 'timeout': timeout},
        )
        if isinstance(response, BaseException):
            raise response
        pages = response if isinstance(response, list) else [response]
        for page in pages:
            yield page

    async def list_commit_pulls(
        self,
        owner: str,
        repo: str,
        commit_sha: str,
        per_page: int = 100,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> AsyncIterator[GitHubResponse[list[PullRequest]]]:
        """Async-generator mirror.

        A page is itself a list of pull requests, so pages are registered explicitly: one
        `GitHubResponse` for one page, a list of them for several.
        """
        self._record(
            'list_commit_pulls',
            owner=owner,
            repo=repo,
            commit_sha=commit_sha,
            per_page=per_page,
            timeout=timeout,
        )
        response = self._resolve_response(
            'list_commit_pulls',
            {'owner': owner, 'repo': repo, 'commit_sha': commit_sha, 'per_page': per_page, 'timeout': timeout},
        )
        if isinstance(response, BaseException):
            raise response
        pages = response if isinstance(response, list) else [response]
        for page in pages:
            yield page

    async def list_pull_request_files(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        per_page: int = 100,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> AsyncIterator[GitHubResponse[list[PullRequestFile]]]:
        """Async-generator mirror.

        A page is itself a list of files, so pages are registered explicitly: one `GitHubResponse`
        for one page, a list of them for several.
        """
        self._record(
            'list_pull_request_files',
            owner=owner,
            repo=repo,
            pull_number=pull_number,
            per_page=per_page,
            timeout=timeout,
        )
        response = self._resolve_response(
            'list_pull_request_files',
            {'owner': owner, 'repo': repo, 'pull_number': pull_number, 'per_page': per_page, 'timeout': timeout},
        )
        if isinstance(response, BaseException):
            raise response
        pages = response if isinstance(response, list) else [response]
        for page in pages:
            yield page

    async def add_labels_to_issue(
        self,
        owner: str,
        repo: str,
        issue_number: int,
        labels: list[str],
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[list[Label]]:
        return self._call(
            'add_labels_to_issue',
            owner=owner,
            repo=repo,
            issue_number=issue_number,
            labels=labels,
            timeout=timeout,
        )

    async def create_workflow_dispatch(
        self,
        owner: str,
        repo: str,
        workflow_id: str | int,
        ref: str,
        inputs: dict[str, str] | None = None,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
        return_run_details: bool = False,
    ) -> GitHubResponse[Any]:
        return self._call(
            'create_workflow_dispatch',
            owner=owner,
            repo=repo,
            workflow_id=workflow_id,
            ref=ref,
            inputs=inputs,
            timeout=timeout,
            return_run_details=return_run_details,
        )

    async def get_workflow_run(
        self,
        owner: str,
        repo: str,
        run_id: int,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[WorkflowRun]:
        return self._call(
            'get_workflow_run',
            owner=owner,
            repo=repo,
            run_id=run_id,
            timeout=timeout,
            retry=retry,
        )

    async def cancel_workflow_run(
        self,
        owner: str,
        repo: str,
        run_id: int,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> None:
        self._call(
            'cancel_workflow_run',
            owner=owner,
            repo=repo,
            run_id=run_id,
            timeout=timeout,
        )

    def enter_shutdown_mode(self, *, rate_limits: RelaxedRateLimits | None = None) -> None:
        self._call('enter_shutdown_mode', rate_limits=rate_limits)

    async def get_combined_commit_status(
        self,
        owner: str,
        repo: str,
        ref: str,
        per_page: int = 100,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> AsyncIterator[GitHubResponse[CombinedCommitStatus]]:
        kwargs = {'owner': owner, 'repo': repo, 'ref': ref, 'per_page': per_page, 'timeout': timeout}
        self._record('get_combined_commit_status', **kwargs)
        response = self._resolve_response('get_combined_commit_status', kwargs)
        if isinstance(response, BaseException):
            raise response
        for page in response if isinstance(response, list) else [response]:
            yield page if isinstance(page, GitHubResponse) else make_response(page)

    async def create_commit_status(
        self,
        owner: str,
        repo: str,
        sha: str,
        *,
        state: CommitStatusState,
        context: str | None = None,
        description: str | None = None,
        target_url: str | None = None,
        timeout: float | None = None,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[CommitStatus]:
        return self._call(
            'create_commit_status',
            owner=owner,
            repo=repo,
            sha=sha,
            state=state,
            context=context,
            description=description,
            target_url=target_url,
            timeout=timeout,
        )

    async def create_check_run(
        self,
        owner: str,
        repo: str,
        name: str,
        head_sha: str,
        status: CheckRunStatus,
        details_url: str | None = None,
        output: dict[str, Any] | None = None,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[CheckRun]:
        return self._call(
            'create_check_run',
            owner=owner,
            repo=repo,
            name=name,
            head_sha=head_sha,
            status=status,
            details_url=details_url,
            output=output,
            timeout=timeout,
        )

    async def update_check_run(
        self,
        owner: str,
        repo: str,
        check_run_id: int,
        status: CheckRunStatus | None = None,
        conclusion: CheckRunConclusion | None = None,
        details_url: str | None = None,
        output: dict[str, Any] | None = None,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[CheckRun]:
        if status == CheckRunStatus.COMPLETED and conclusion is None:
            raise ValueError("A conclusion is required when a check run status is 'completed'.")
        return self._call(
            'update_check_run',
            owner=owner,
            repo=repo,
            check_run_id=check_run_id,
            status=status,
            conclusion=conclusion,
            details_url=details_url,
            output=output,
            timeout=timeout,
        )

    async def list_workflow_runs(
        self,
        owner: str,
        repo: str,
        workflow_id: str | int,
        per_page: int = 30,
        timeout: float | None = None,
        *,
        branch: str | None = None,
        event: str | None = None,
        created: str | None = None,
        retry: RetryPolicy | None = None,
    ) -> AsyncIterator[GitHubResponse[WorkflowRunsList]]:
        kwargs = {
            'owner': owner,
            'repo': repo,
            'workflow_id': workflow_id,
            'per_page': per_page,
            'timeout': timeout,
            'branch': branch,
            'event': event,
            'created': created,
        }
        self._record('list_workflow_runs', **kwargs)
        response = self._resolve_response('list_workflow_runs', kwargs)
        if isinstance(response, BaseException):
            raise response
        pages = response if isinstance(response, list) else [response]
        for page in pages:
            if isinstance(page, GitHubResponse):
                yield page
            else:
                yield GitHubResponse.model_validate({'data': page, 'headers': {}})

    async def list_workflow_run_artifacts(
        self,
        owner: str,
        repo: str,
        run_id: int,
        per_page: int = 30,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> AsyncIterator[GitHubResponse[ArtifactsList]]:
        """Async-generator mirror. A registered response may be a single page or a list of pages."""
        self._record(
            'list_workflow_run_artifacts',
            owner=owner,
            repo=repo,
            run_id=run_id,
            per_page=per_page,
            timeout=timeout,
        )
        response = self._resolve_response(
            'list_workflow_run_artifacts',
            {'owner': owner, 'repo': repo, 'run_id': run_id, 'per_page': per_page, 'timeout': timeout},
        )
        if isinstance(response, BaseException):
            raise response
        pages = response if isinstance(response, list) else [response]
        for page in pages:
            if isinstance(page, GitHubResponse):
                yield page
            else:
                yield GitHubResponse.model_validate({'data': page, 'headers': {}})

    async def list_workflow_jobs(
        self,
        owner: str,
        repo: str,
        run_id: int,
        per_page: int = 30,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> AsyncIterator[GitHubResponse[WorkflowJobsList]]:
        """Async-generator mirror. A registered response may be a single page or a list of pages."""
        self._record(
            'list_workflow_jobs',
            owner=owner,
            repo=repo,
            run_id=run_id,
            per_page=per_page,
            timeout=timeout,
            retry=retry,
        )
        response = self._resolve_response(
            'list_workflow_jobs',
            {'owner': owner, 'repo': repo, 'run_id': run_id, 'per_page': per_page, 'timeout': timeout},
        )
        if isinstance(response, BaseException):
            raise response
        pages = response if isinstance(response, list) else [response]
        for page in pages:
            if isinstance(page, GitHubResponse):
                yield page
            else:
                yield GitHubResponse.model_validate({'data': page, 'headers': {}})

    async def download_artifact(
        self,
        archive_download_url: str,
        dest_path: Any,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> None:
        """Side-effecting mirror that returns ``None``; registered exceptions are raised."""
        self._record(
            'download_artifact',
            archive_download_url=archive_download_url,
            dest_path=dest_path,
            timeout=timeout,
        )
        response = self._resolve_response(
            'download_artifact',
            {'archive_download_url': archive_download_url, 'dest_path': dest_path, 'timeout': timeout},
        )
        if isinstance(response, BaseException):
            raise response
        Path(dest_path).mkdir(parents=True, exist_ok=True)
        return None

    async def get_ref(
        self,
        owner: str,
        repo: str,
        ref: str,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[GitReference]:
        return self._call('get_ref', owner=owner, repo=repo, ref=ref, timeout=timeout)

    async def get_tag(
        self,
        owner: str,
        repo: str,
        tag_sha: str,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[GitTag]:
        return self._call('get_tag', owner=owner, repo=repo, tag_sha=tag_sha, timeout=timeout)

    async def create_ref(
        self,
        owner: str,
        repo: str,
        ref: str,
        sha: str,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[GitReference]:
        return self._call('create_ref', owner=owner, repo=repo, ref=ref, sha=sha, timeout=timeout)

    async def get_content(
        self,
        owner: str,
        repo: str,
        path: str,
        ref: str | None = None,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[FileContent]:
        return self._call('get_content', owner=owner, repo=repo, path=path, ref=ref, timeout=timeout)

    async def create_or_update_file_contents(
        self,
        owner: str,
        repo: str,
        path: str,
        message: str,
        content: str,
        sha: str | None = None,
        branch: str | None = None,
        timeout: float | None = None,
        *,
        retry: RetryPolicy | None = None,
    ) -> GitHubResponse[FileCommit]:
        return self._call(
            'create_or_update_file_contents',
            owner=owner,
            repo=repo,
            path=path,
            message=message,
            content=content,
            sha=sha,
            branch=branch,
            timeout=timeout,
        )

    def with_rate_limit(self, rate_limiter: InstrumentedAsyncLimiter) -> Self:
        self._record('with_rate_limit', rate_limiter=rate_limiter)
        return copy(self)

    async def aclose(self) -> None:
        return None

    # ------------------------------------------------------------------
    # Inspection / assertions
    # ------------------------------------------------------------------

    def calls_to(self, method: str) -> list[RecordedRequest]:
        """Return every recorded call to *method*."""
        return [r for r in self.requests if r.method == method]

    def last_call(self, method: str) -> RecordedRequest:
        """Return the most recent recorded call to *method*, raising if there are none.

        Use when strict full-kwargs assertion is too tedious (e.g. a long PR body) and
        you want to inspect individual fields with plain asserts.
        """
        calls = self.calls_to(method)
        if not calls:
            raise AssertionError(f'No calls to {method!r} were recorded.')
        return calls[-1]

    def assert_called_with(self, method: str, **expected_kwargs: Any) -> RecordedRequest:
        """Assert *method* was called at least once with EXACTLY *expected_kwargs*.

        Strict equality: every keyword the implementation passed must appear in
        *expected_kwargs* and vice versa. Missing or extra keys both fail. Returns
        the first matching call.
        """
        matches = [r for r in self.calls_to(method) if r.kwargs == expected_kwargs]
        if not matches:
            raise AssertionError(
                f'No call to {method!r} matched {expected_kwargs!r}. Recorded calls: {self.calls_to(method)}'
            )
        return matches[0]

    def assert_called_once_with(self, method: str, **expected_kwargs: Any) -> RecordedRequest:
        """Assert *method* was called exactly once with EXACTLY *expected_kwargs*.

        Strict equality, mirrors `Mock.assert_called_once_with`.
        """
        calls = self.calls_to(method)
        if len(calls) != 1:
            raise AssertionError(f'Expected exactly one call to {method!r}, got {len(calls)}. Recorded calls: {calls}')
        only_call = calls[0]
        if only_call.kwargs != expected_kwargs:
            raise AssertionError(
                f'Expected one call to {method!r} with {expected_kwargs!r}, got kwargs {only_call.kwargs!r}.'
            )
        return only_call

    def assert_not_called(self, method: str) -> None:
        """Assert that *method* was never called."""
        calls = self.calls_to(method)
        if calls:
            raise AssertionError(f'Expected no calls to {method!r}, but got: {calls}')

    def assert_all_responses_consumed(self) -> None:
        """Assert every one-shot mock registered has been consumed by a call.

        Use in tests that depend on a queued sequence firing (e.g. retry logic). Sticky
        mocks are not affected; only one-shots are tracked.
        """
        pending = {method: queue for method, queue in self._oneshot_mocks.items() if queue}
        if pending:
            details = '; '.join(f'{method}: {len(queue)} remaining' for method, queue in pending.items())
            raise AssertionError(f'One-shot responses were not consumed -> {details}')

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _record(self, method: str, **kwargs: Any) -> None:
        self.requests.append(RecordedRequest(method=method, kwargs=kwargs))

    def _call(self, method: str, **call_kwargs: Any) -> Any:
        self._record(method, **call_kwargs)
        response = self._resolve_response(method, call_kwargs)
        if isinstance(response, BaseException):
            raise _as_client_would_raise(response)
        if isinstance(response, GitHubResponse):
            return response
        return GitHubResponse.model_validate({'data': response, 'headers': {}})

    def _resolve_response(self, method: str, call_kwargs: dict[str, Any]) -> Any:
        # 1. One-shot queue: FIFO, first match wins, consumed.
        queue = self._oneshot_mocks.get(method, [])
        for i, entry in enumerate(queue):
            if self._matches(call_kwargs, entry.match_kwargs):
                queue.pop(i)
                return entry.response

        # 2. Sticky mocks: most-recent registration wins.
        for entry in reversed(self._sticky_mocks.get(method, [])):
            if self._matches(call_kwargs, entry.match_kwargs):
                return entry.response

        # 3. Built-in default for this method.
        factory = self._default_response_factories.get(method)
        if factory is None:
            raise AssertionError(
                f'No mock registered for {method!r} and no built-in default. '
                f'Call fake_async_github.mock_response({method!r}, ...) in your test.'
            )
        return factory()

    @staticmethod
    def _matches(call_kwargs: dict[str, Any], match_kwargs: dict[str, Any]) -> bool:
        return all(k in call_kwargs and call_kwargs[k] == v for k, v in match_kwargs.items())
