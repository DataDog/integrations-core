"""Per-endpoint success tests plus the registry-driven cross-cutting error/header tests."""

from __future__ import annotations

import json
from contextlib import AbstractContextManager
from contextlib import nullcontext as does_not_raise
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from pydantic import ValidationError

from ddev.utils.github_async import AsyncGitHubClient, GitHubResponse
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
    GitHubUser,
    GitReference,
    GitTag,
    IssueComment,
    JobStep,
    JobStepStatus,
    Label,
    PullRequest,
    PullRequestFile,
    PullRequestFileStatus,
    PullRequestReviewComment,
    PullRequestSimple,
    PullRequestState,
    WorkflowDispatchResult,
    WorkflowJob,
    WorkflowJobConclusion,
    WorkflowJobsList,
    WorkflowJobStatus,
    WorkflowRun,
    WorkflowRunsList,
)
from ddev.utils.github_errors import GitHubAuthenticationError, GitHubBodyTooLongError
from tests.utils.github_async.helpers import (
    ENDPOINT_CALLS,
    TOKEN,
    RecordingObserver,
    first_page,
    json_response,
    make_client,
)
from tests.utils.github_async.payloads import (
    artifact,
    check_run_payload,
    combined_commit_status_payload,
    commit_status_payload,
    file_commit_payload,
    file_content_payload,
    full_pull_request_payload,
    git_ref_payload,
    git_tag_payload,
    issue_comment_payload,
    pr_review_comment_payload,
    pull_request_file_payload,
    pull_request_payload,
    workflow_job,
    workflow_run_payload,
)

if TYPE_CHECKING:
    from tests.utils.github_async.helpers import EndpointCase


async def test_create_workflow_dispatch_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert "/actions/workflows/my-workflow.yml/dispatches" in request.url.path
        body = json.loads(request.content)
        assert body["ref"] == "main"
        assert body["return_run_details"] is True
        assert "inputs" not in body
        return json_response(
            {
                "workflow_run_id": 999,
                "run_url": "https://api.github.com/repos/owner/repo/actions/runs/999",
                "html_url": "https://github.com/owner/repo/actions/runs/999",
            },
            headers={"x-ratelimit-remaining": "59"},
        )

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_workflow_dispatch("owner", "repo", "my-workflow.yml", "main", return_run_details=True)
    assert isinstance(result, GitHubResponse)
    assert isinstance(result.data, WorkflowDispatchResult)
    assert result.data.workflow_run_id == 999
    assert result.headers.get("x-ratelimit-remaining") == "59"


async def test_create_workflow_dispatch_with_inputs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["inputs"] == {"env": "prod"}
        assert body["return_run_details"] is True
        return json_response(
            {
                "workflow_run_id": 1,
                "run_url": "https://api.github.com/repos/o/r/actions/runs/1",
                "html_url": "https://github.com/o/r/actions/runs/1",
            }
        )

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_workflow_dispatch(
        "o", "r", 123, "main", inputs={"env": "prod"}, return_run_details=True
    )
    assert result.data.workflow_run_id == 1


async def test_create_workflow_dispatch_omits_return_run_details_when_false() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert "return_run_details" not in body
        return httpx.Response(204)

    client = make_client(httpx.MockTransport(handler))
    await client.create_workflow_dispatch("o", "r", "wf.yml", "main")


# ---------------------------------------------------------------------------
# get_workflow_run
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "is_completed"),
    [("completed", True), ("in_progress", False), ("queued", False)],
    ids=["completed", "in_progress", "queued"],
)
async def test_get_workflow_run_success(status: str, is_completed: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert "/actions/runs/42" in request.url.path
        return json_response(workflow_run_payload(status=status))

    client = make_client(httpx.MockTransport(handler))
    result = await client.get_workflow_run("owner", "repo", 42)
    assert isinstance(result.data, WorkflowRun)
    assert result.data.id == 42
    assert result.data.status == status
    assert result.data.is_completed is is_completed


async def test_list_workflow_runs_filters_and_paginates():
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/repos/owner/repo/actions/workflows/test-batch.yml/runs"
        paths.append(str(request.url))
        if len(paths) == 1:
            assert dict(request.url.params) == {
                "per_page": "100",
                "branch": "master",
                "event": "workflow_dispatch",
                "created": ">=2026-11-08T00:00:00Z",
            }
            return json_response(
                {"total_count": 2, "workflow_runs": [workflow_run_payload(id=1, display_title="first")]},
                headers={
                    "link": (
                        '<https://api.github.com/repos/owner/repo/actions/workflows/test-batch.yml/runs?page=2>; '
                        'rel="next"'
                    )
                },
            )
        assert dict(request.url.params) == {"page": "2"}
        return json_response({"total_count": 2, "workflow_runs": [workflow_run_payload(id=2, display_title="second")]})

    client = make_client(httpx.MockTransport(handler))
    pages = [
        page
        async for page in client.list_workflow_runs(
            "owner",
            "repo",
            "test-batch.yml",
            per_page=100,
            branch="master",
            event="workflow_dispatch",
            created=">=2026-11-08T00:00:00Z",
        )
    ]
    assert len(paths) == 2
    assert all(isinstance(page.data, WorkflowRunsList) for page in pages)
    assert [(run.id, run.display_title) for page in pages for run in page.data.workflow_runs] == [
        (1, "first"),
        (2, "second"),
    ]


async def test_list_workflow_run_artifacts_single_page() -> None:
    artifacts = [artifact(1), artifact(2)]

    def handler(_: httpx.Request) -> httpx.Response:
        return json_response({"total_count": 2, "artifacts": artifacts})

    client = make_client(httpx.MockTransport(handler))
    pages = []
    async for page in client.list_workflow_run_artifacts("owner", "repo", 1):
        pages.append(page)

    assert len(pages) == 1
    assert isinstance(pages[0].data, ArtifactsList)
    assert pages[0].data.total_count == 2
    assert len(pages[0].data.artifacts) == 2


async def test_list_workflow_run_artifacts_per_page_forwarded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["per_page"] == "100"
        return json_response({"total_count": 0, "artifacts": []})

    client = make_client(httpx.MockTransport(handler))
    async for _ in client.list_workflow_run_artifacts("owner", "repo", 1, per_page=100):
        pass


async def test_list_workflow_jobs_single_page():
    jobs = [
        workflow_job(1),
        workflow_job(
            2,
            status="in_progress",
            conclusion=None,
            steps=[
                {"name": "Run the tests", "status": "completed", "conclusion": "success", "number": 1},
                {"name": "Post Run the tests", "status": "pending", "conclusion": None, "number": 18},
            ],
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert "/actions/runs/42/jobs" in request.url.path
        return json_response({"total_count": 2, "jobs": jobs})

    client = make_client(httpx.MockTransport(handler))
    pages = []
    async for page in client.list_workflow_jobs("owner", "repo", 42):
        pages.append(page)

    assert len(pages) == 1
    assert isinstance(pages[0].data, WorkflowJobsList)
    assert pages[0].data.total_count == 2

    first, second = pages[0].data.jobs
    assert isinstance(first, WorkflowJob)
    assert first.status is WorkflowJobStatus.COMPLETED
    assert first.conclusion is WorkflowJobConclusion.SUCCESS
    assert second.status is WorkflowJobStatus.IN_PROGRESS
    assert second.conclusion is None
    assert second.html_url == "https://github.com/owner/repo/actions/runs/42/job/2"

    # A step's status is its own StrEnum; its conclusion has no declared enum (stays str).
    step = first.steps[0]
    assert isinstance(step, JobStep)
    assert step.status is JobStepStatus.COMPLETED


async def test_list_workflow_jobs_unexpected_status_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response({"total_count": 1, "jobs": [workflow_job(1, status="bogus")]})

    client = make_client(httpx.MockTransport(handler))
    with pytest.raises(ValidationError):
        async for _ in client.list_workflow_jobs("owner", "repo", 42):
            pass


async def test_list_workflow_jobs_per_page_forwarded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["per_page"] == "100"
        return json_response({"total_count": 0, "jobs": []})

    client = make_client(httpx.MockTransport(handler))
    async for _ in client.list_workflow_jobs("owner", "repo", 42, per_page=100):
        pass


async def test_create_issue_comment_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert "/issues/7/comments" in request.url.path
        body = json.loads(request.content)
        assert body["body"] == "LGTM"
        return json_response(issue_comment_payload(body="LGTM"), status_code=201)

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_issue_comment("owner", "repo", 7, "LGTM")
    assert isinstance(result.data, IssueComment)
    assert result.data.body == "LGTM"
    assert isinstance(result.data.user, GitHubUser)
    assert result.data.user.login == "octocat"


# Deliberately a literal rather than `COMMENT_BODY_LIMIT`: a test that reads the same constant the
# guard reads would pass no matter what that constant said.
GITHUB_COMMENT_HARD_LIMIT = 65_536


def _validation_failed(*messages: str) -> httpx.Response:
    """A 422 shaped the way GitHub shapes one: generic top-level message, specifics per error.

    `code` is `custom`, which is what GitHub documents when there is no dedicated code.
    """
    return json_response(
        {
            "message": "Validation Failed",
            "errors": [
                {"resource": "IssueComment", "code": "custom", "field": "body", "message": message}
                for message in messages
            ],
        },
        status_code=422,
    )


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda client, body: client.create_issue_comment("o", "r", 7, body), id="create"),
        pytest.param(lambda client, body: client.update_issue_comment("o", "r", 99, body), id="update"),
    ],
)
async def test_an_oversized_comment_body_is_refused_before_the_request(call):
    """No point spending a round-trip on a body GitHub is certain to reject."""
    requested = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requested
        requested = True
        return json_response(issue_comment_payload())

    client = make_client(httpx.MockTransport(handler))
    with pytest.raises(GitHubBodyTooLongError):
        await call(client, "x" * (GITHUB_COMMENT_HARD_LIMIT + 1))

    assert requested is False


async def test_a_comment_body_exactly_at_the_limit_is_sent():
    """The guard rejects over the limit, not at it."""
    body = "x" * GITHUB_COMMENT_HARD_LIMIT

    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == {"body": body}
        return json_response(issue_comment_payload(body=body), status_code=201)

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_issue_comment("o", "r", 7, body)
    assert result.data.body == body


async def test_the_comment_body_limit_is_measured_in_bytes_not_characters():
    """GitHub states the limit in characters; bytes is the conservative reading of it.

    This body is under the limit in characters and over it in bytes, so it pins which unit is used.
    """
    body = "\u00e9" * (GITHUB_COMMENT_HARD_LIMIT // 2 + 1)  # two bytes each
    assert len(body) < GITHUB_COMMENT_HARD_LIMIT < len(body.encode("utf-8"))

    client = make_client(httpx.MockTransport(lambda request: json_response(issue_comment_payload())))
    with pytest.raises(GitHubBodyTooLongError):
        await client.create_issue_comment("o", "r", 7, body)


async def test_githubs_own_too_long_rejection_becomes_the_same_error():
    """One type for both sources, so a caller never parses a 422 payload to learn it must send less."""
    client = make_client(
        httpx.MockTransport(lambda request: _validation_failed("body is too long (maximum is 65536 characters)"))
    )

    with pytest.raises(GitHubBodyTooLongError) as exc_info:
        await client.create_issue_comment("o", "r", 7, "short")

    assert "too long" in exc_info.value.github_message
    assert exc_info.value.size is None  # It was GitHub's measurement, not ours.


async def test_a_validation_failure_that_is_not_about_length_stays_an_http_error():
    """GitHub documents 422 here as validation failed *or* spammed, and sending less cannot fix spam."""
    client = make_client(
        httpx.MockTransport(lambda request: _validation_failed("was flagged as spam and cannot be created"))
    )

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await client.create_issue_comment("o", "r", 7, "short")

    assert not isinstance(exc_info.value, GitHubBodyTooLongError)
    assert exc_info.value.response.status_code == 422


async def test_a_non_validation_status_is_never_read_as_too_long():
    """A 500 whose body happens to mention length is a server error, not a length problem."""
    client = make_client(httpx.MockTransport(lambda request: json_response({"message": "too long"}, status_code=500)))

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await client.create_issue_comment("o", "r", 7, "short")

    assert not isinstance(exc_info.value, GitHubBodyTooLongError)
    assert exc_info.value.response.status_code == 500


# Deliberately a literal rather than `MAX_PER_PAGE`, for the same reason as the comment-body limit.
GITHUB_PAGE_SIZE_LIMIT = 100


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(
            lambda client, size: first_page(client.list_workflow_runs("o", "r", "test-batch.yml", per_page=size)),
            id="list_workflow_runs",
        ),
        pytest.param(
            lambda client, size: first_page(client.list_workflow_run_artifacts("o", "r", 1, per_page=size)),
            id="list_workflow_run_artifacts",
        ),
        pytest.param(
            lambda client, size: first_page(client.list_workflow_jobs("o", "r", 42, per_page=size)),
            id="list_workflow_jobs",
        ),
        pytest.param(
            lambda client, size: first_page(client.list_issue_comments("o", "r", 7, per_page=size)),
            id="list_issue_comments",
        ),
        pytest.param(lambda client, size: client.list_pull_requests("o", "r", per_page=size), id="list_pull_requests"),
    ],
)
async def test_an_out_of_range_page_size_is_refused_before_the_request(call):
    """GitHub serves 100 for a larger value instead of failing, so only this guard surfaces the mistake."""
    requested = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requested
        requested = True
        return json_response([])

    client = make_client(httpx.MockTransport(handler))
    with pytest.raises(ValueError, match="per_page"):
        await call(client, GITHUB_PAGE_SIZE_LIMIT + 1)

    assert requested is False


@pytest.mark.parametrize(
    ("per_page", "expectation"),
    [
        pytest.param(0, pytest.raises(ValueError), id="below-range"),
        pytest.param(1, does_not_raise(), id="smallest-page"),
        pytest.param(GITHUB_PAGE_SIZE_LIMIT, does_not_raise(), id="largest-page"),
        pytest.param(GITHUB_PAGE_SIZE_LIMIT + 1, pytest.raises(ValueError), id="above-range"),
    ],
)
async def test_the_accepted_page_sizes_are_one_to_githubs_maximum(per_page, expectation):
    """A page size GitHub ignores, 0 included, is a caller mistake worth naming rather than silently sending."""
    client = make_client(httpx.MockTransport(lambda request: json_response([])))
    with expectation:
        await client.list_pull_requests("o", "r", per_page=per_page)


async def test_an_unreadable_validation_response_is_not_assumed_to_be_about_length():
    """The pre-flight guard already measured this body, so an unreadable 422 is not about length.

    Assuming otherwise would spend a request on a fallback that cannot work and bury the real cause.
    """
    client = make_client(httpx.MockTransport(lambda request: httpx.Response(422, text="<html>nope</html>")))

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await client.create_issue_comment("o", "r", 7, "short")

    assert not isinstance(exc_info.value, GitHubBodyTooLongError)


async def test_update_issue_comment_success():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert request.url.path == "/repos/owner/repo/issues/comments/99"
        assert json.loads(request.content) == {"body": "edited"}
        return json_response(issue_comment_payload(id=99, body="edited"))

    client = make_client(httpx.MockTransport(handler))
    result = await client.update_issue_comment("owner", "repo", 99, "edited")
    assert isinstance(result.data, IssueComment)
    assert (result.data.id, result.data.body) == (99, "edited")


async def test_list_issue_comments_success():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/repos/owner/repo/issues/7/comments"
        assert request.url.params["per_page"] == "100"
        # The response body is a bare array, not an object with a wrapper key.
        return json_response([issue_comment_payload(id=1), issue_comment_payload(id=2, body="second")])

    client = make_client(httpx.MockTransport(handler))
    pages = [page async for page in client.list_issue_comments("owner", "repo", 7)]

    assert len(pages) == 1
    comments = pages[0].data
    assert [comment.id for comment in comments] == [1, 2]
    assert all(isinstance(comment, IssueComment) for comment in comments)
    assert comments[1].body == "second"


async def test_list_issue_comments_follows_link_header():
    """The run reporter must see every comment, or it creates a duplicate instead of editing its own."""
    second_page_url = "https://api.github.com/repos/owner/repo/issues/7/comments?page=2"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("page") == "2":
            return json_response([issue_comment_payload(id=2, body="second")])
        return json_response(
            [issue_comment_payload(id=1)],
            headers={"link": f'<{second_page_url}>; rel="next"'},
        )

    client = make_client(httpx.MockTransport(handler))
    pages = [page async for page in client.list_issue_comments("owner", "repo", 7)]

    assert [comment.id for page in pages for comment in page.data] == [1, 2]


async def test_create_pr_review_comment_success_with_position() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "/pulls/3/comments" in request.url.path
        body = json.loads(request.content)
        assert body["commit_id"] == "abc123"
        assert body["path"] == "src/foo.py"
        assert body["position"] == 5
        assert "line" not in body
        return json_response(pr_review_comment_payload(), status_code=201)

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_pr_review_comment(
        "owner", "repo", 3, "Nice change", "abc123", "src/foo.py", position=5
    )
    assert isinstance(result.data, PullRequestReviewComment)
    assert result.data.commit_id == "abc123"
    assert isinstance(result.data.user, GitHubUser)
    assert result.data.user.login == "reviewer"


async def test_create_pr_review_comment_success_with_line_and_side() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["line"] == 10
        assert body["side"] == "RIGHT"
        assert "position" not in body
        return json_response(pr_review_comment_payload(), status_code=201)

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_pr_review_comment("o", "r", 1, "comment", "abc123", "file.py", line=10, side="RIGHT")
    assert isinstance(result.data, PullRequestReviewComment)


async def test_create_pull_request_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert "/repos/owner/repo/pulls" in request.url.path
        body = json.loads(request.content)
        assert body == {
            "title": "Fix bug",
            "head": "alice/fix",
            "base": "master",
            "body": "Fix description",
            "draft": False,
        }
        return json_response(full_pull_request_payload(number=42), status_code=201)

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_pull_request("owner", "repo", "Fix bug", "alice/fix", "master", "Fix description")
    assert isinstance(result.data, PullRequest)
    assert result.data.number == 42
    assert result.data.html_url == "https://github.com/owner/repo/pull/42"


async def test_create_pull_request_draft_true_forwarded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["draft"] is True
        return json_response(full_pull_request_payload(number=7), status_code=201)

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_pull_request("o", "r", "T", "h", "b", draft=True)
    assert result.data.number == 7


async def test_get_pull_request_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert "/repos/owner/repo/pulls/5" in request.url.path
        return json_response(full_pull_request_payload(number=5, state="open"))

    client = make_client(httpx.MockTransport(handler))
    result = await client.get_pull_request("owner", "repo", 5)
    assert isinstance(result.data, PullRequest)
    assert result.data.number == 5
    assert result.data.state is PullRequestState.OPEN


async def test_get_pull_request_unexpected_state_raises() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return json_response(full_pull_request_payload(number=5, state="merged"))

    client = make_client(httpx.MockTransport(handler))
    with pytest.raises(ValidationError):
        await client.get_pull_request("o", "r", 5)


async def test_list_pull_requests_success():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/repos/owner/repo/pulls"
        assert request.url.params.get("state") == "all"
        assert request.url.params.get("head") == "owner:alice/backport-123-to-7.62.x"
        return json_response(
            [
                pull_request_payload(number=5, state="closed"),
                pull_request_payload(number=6, state="closed"),
            ]
        )

    client = make_client(httpx.MockTransport(handler))
    result = await client.list_pull_requests("owner", "repo", state="all", head="owner:alice/backport-123-to-7.62.x")
    assert [pr.number for pr in result.data] == [5, 6]
    assert all(isinstance(pr, PullRequestSimple) for pr in result.data)


async def test_list_pull_requests_empty_result():
    client = make_client(httpx.MockTransport(lambda r: json_response([])))
    result = await client.list_pull_requests("o", "r")
    assert result.data == []


async def test_list_pull_requests_defaults_to_open_and_omits_optional_filters():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params.get("state") == "open"
        assert "head" not in request.url.params
        assert "base" not in request.url.params
        return json_response([])

    client = make_client(httpx.MockTransport(handler))
    await client.list_pull_requests("o", "r")


async def test_list_pull_requests_forwards_base_filter():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params.get("base") == "7.62.x"
        return json_response([pull_request_payload(number=1)])

    client = make_client(httpx.MockTransport(handler))
    result = await client.list_pull_requests("o", "r", base="7.62.x")
    assert result.data[0].number == 1


async def test_list_pull_request_files_success():
    """Spans two pages because stopping at the first would plan a subset of the targets and still
    report success, so the run would go green having never tested the rest of the change.
    """
    second_page_url = "https://api.github.com/repos/owner/repo/pulls/25074/files?page=2"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/repos/owner/repo/pulls/25074/files"
        if request.url.params.get("page") == "2":
            return json_response(
                [
                    pull_request_file_payload(
                        filename="disk/renamed.py",
                        status="renamed",
                        previous_filename="disk/original.py",
                    )
                ]
            )
        assert request.url.params["per_page"] == "100"
        # The response body is a bare array, not an object with a wrapper key.
        return json_response(
            [
                pull_request_file_payload(filename="disk/tests/test_unit.py"),
                pull_request_file_payload(filename="disk/removed.py", status="removed"),
            ],
            headers={"link": f'<{second_page_url}>; rel="next"'},
        )

    client = make_client(httpx.MockTransport(handler))
    pages = [page async for page in client.list_pull_request_files("owner", "repo", 25074)]

    assert len(pages) == 2
    files = [changed for page in pages for changed in page.data]
    assert all(isinstance(changed, PullRequestFile) for changed in files)
    assert [changed.filename for changed in files] == [
        "disk/tests/test_unit.py",
        "disk/removed.py",
        "disk/renamed.py",
    ]
    assert [changed.status for changed in files] == [
        PullRequestFileStatus.MODIFIED,
        PullRequestFileStatus.REMOVED,
        PullRequestFileStatus.RENAMED,
    ]
    # A rename's source path is a changed path too, so a caller that loses it misses the work.
    assert [changed.previous_filename for changed in files] == [None, None, "disk/original.py"]


async def test_list_commit_pulls_success():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/repos/owner/repo/commits/31014335d4/pulls"
        assert request.url.params["per_page"] == "100"
        # The abbreviated `pull-request-simple` form, which is what this endpoint returns.
        return json_response([pull_request_payload(number=25082)])

    client = make_client(httpx.MockTransport(handler))
    pages = [page async for page in client.list_commit_pulls("owner", "repo", "31014335d4")]

    assert [pull.number for page in pages for pull in page.data] == [25082]


async def test_add_labels_to_issue_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert "/repos/owner/repo/issues/3/labels" in request.url.path
        body = json.loads(request.content)
        assert body == {"labels": ["qa/skip-qa", "backport/7.62.x"]}
        return json_response([{"id": 1, "name": "qa/skip-qa"}, {"id": 2, "name": "backport/7.62.x"}], status_code=200)

    client = make_client(httpx.MockTransport(handler))
    result = await client.add_labels_to_issue("owner", "repo", 3, ["qa/skip-qa", "backport/7.62.x"])
    assert [label.name for label in result.data] == ["qa/skip-qa", "backport/7.62.x"]
    assert all(isinstance(label, Label) for label in result.data)


async def test_get_combined_commit_status_follows_pages():
    path = "/repos/o/r/commits/release%2F7.62/status"
    target_url = "https://github.com/o/r/actions/runs/1"
    next_url = f"https://api.github.com{path}?per_page=1&page=2"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.raw_path.split(b"?")[0] == path.encode()
        assert request.url.params["per_page"] == "1"
        if request.url.params.get("page") == "2":
            return json_response(
                combined_commit_status_payload(
                    commit_status_payload(context="ci", target_url=target_url), total_count=2
                )
            )
        return json_response(
            combined_commit_status_payload(commit_status_payload(context="other"), total_count=2),
            headers={"Link": f'<{next_url}>; rel="next"'},
        )

    client = make_client(httpx.MockTransport(handler))
    first, second = [
        page.data async for page in client.get_combined_commit_status("o", "r", "release/7.62", per_page=1)
    ]

    assert first == CombinedCommitStatus(
        state="pending",
        sha="abc",
        total_count=2,
        statuses=[CommitStatus(id=1, state="success", context="other", description=None, target_url=None)],
    )
    assert second.statuses == [
        CommitStatus(id=1, state="success", context="ci", description=None, target_url=target_url)
    ]


async def test_create_commit_status_success():
    target_url = "https://github.com/o/r/actions/runs/1"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/repos/o/r/statuses/abc"
        assert json.loads(request.content) == {
            "state": "success",
            "context": "ci",
            "description": "Tests passed",
            "target_url": target_url,
        }
        return json_response(
            commit_status_payload(context="ci", description="Tests passed", target_url=target_url),
            status_code=201,
        )

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_commit_status(
        "o",
        "r",
        "abc",
        state=CommitStatusState.SUCCESS,
        context="ci",
        description="Tests passed",
        target_url=target_url,
    )
    assert result.data == CommitStatus(
        id=1, state="success", context="ci", description="Tests passed", target_url=target_url
    )


async def test_create_check_run_success() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert "/repos/o/r/check-runs" in request.url.path
        captured.update(json.loads(request.content))
        return json_response(check_run_payload(name=captured["name"], head_sha=captured["head_sha"]))

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_check_run("o", "r", name="ck", head_sha="abc", status="in_progress")
    assert isinstance(result.data, CheckRun)
    assert result.data.id == 1
    assert result.data.status is CheckRunStatus.IN_PROGRESS
    assert captured == {"name": "ck", "head_sha": "abc", "status": "in_progress"}


async def test_create_check_run_with_optional_fields() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return json_response(check_run_payload())

    client = make_client(httpx.MockTransport(handler))
    await client.create_check_run(
        "o",
        "r",
        name="ck",
        head_sha="abc",
        status="in_progress",
        details_url="https://x",
        output={"title": "t", "summary": "s"},
    )
    assert captured["details_url"] == "https://x"
    assert captured["output"] == {"title": "t", "summary": "s"}


async def test_update_check_run_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert "/repos/o/r/check-runs/77" in request.url.path
        return json_response(check_run_payload(id=77, status="completed", conclusion="success"))

    client = make_client(httpx.MockTransport(handler))
    result = await client.update_check_run("o", "r", 77, status="completed", conclusion="success")
    assert result.data.status is CheckRunStatus.COMPLETED
    assert result.data.conclusion is CheckRunConclusion.SUCCESS


async def test_update_check_run_omits_unset_fields() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return json_response(check_run_payload(id=77))

    client = make_client(httpx.MockTransport(handler))
    await client.update_check_run("o", "r", 77, conclusion="failure")
    assert captured == {"conclusion": "failure"}


async def test_update_check_run_requires_conclusion_when_completed() -> None:
    requested = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requested
        requested = True
        return json_response(check_run_payload())

    client = make_client(httpx.MockTransport(handler))
    with pytest.raises(ValueError, match="conclusion is required"):
        await client.update_check_run("o", "r", 77, status="completed")
    assert requested is False


async def test_update_check_run_unexpected_status_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(check_run_payload(id=77, status="bogus"))

    client = make_client(httpx.MockTransport(handler))
    with pytest.raises(ValidationError):
        await client.update_check_run("o", "r", 77, status="in_progress")


async def test_get_ref_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/repos/owner/repo/git/ref/heads/7.56.x"
        return json_response(git_ref_payload(ref="refs/heads/7.56.x", sha="d" * 40))

    client = make_client(httpx.MockTransport(handler))
    result = await client.get_ref("owner", "repo", "heads/7.56.x")
    assert isinstance(result.data, GitReference)
    assert result.data.object.sha == "d" * 40


async def test_get_tag_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == f"/repos/owner/repo/git/tags/{'t' * 40}"
        return json_response(git_tag_payload(tag="7.85.0-rc.8", object_sha="c" * 40))

    client = make_client(httpx.MockTransport(handler))
    result = await client.get_tag("owner", "repo", "t" * 40)
    assert isinstance(result.data, GitTag)
    # The commit the annotated tag wraps, not the tag object's own SHA.
    assert result.data.object.sha == "c" * 40
    assert result.data.object.type == "commit"


async def test_create_ref_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/repos/owner/repo/git/refs"
        assert json.loads(request.content) == {"ref": "refs/heads/feature", "sha": "a" * 40}
        return json_response(git_ref_payload(ref="refs/heads/feature", sha="a" * 40), status_code=201)

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_ref("owner", "repo", "refs/heads/feature", "a" * 40)
    assert isinstance(result.data, GitReference)
    assert result.data.ref == "refs/heads/feature"


async def test_get_content_success_forwards_ref() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/repos/owner/repo/contents/release.json"
        assert request.url.params["ref"] == "7.56.x"
        return json_response(file_content_payload(content="e30K", sha="b" * 40))

    client = make_client(httpx.MockTransport(handler))
    result = await client.get_content("owner", "repo", "release.json", ref="7.56.x")
    assert isinstance(result.data, FileContent)
    assert result.data.content == "e30K"
    assert result.data.sha == "b" * 40


async def test_get_content_omits_ref_when_not_given() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "ref" not in request.url.params
        return json_response(file_content_payload())

    client = make_client(httpx.MockTransport(handler))
    await client.get_content("owner", "repo", "release.json")


async def test_create_or_update_file_contents_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == "/repos/owner/repo/contents/release.json"
        assert json.loads(request.content) == {
            "message": "bump",
            "content": "e30K",
            "sha": "b" * 40,
            "branch": "feature",
        }
        return json_response(file_commit_payload(commit_sha="c" * 40), status_code=201)

    client = make_client(httpx.MockTransport(handler))
    result = await client.create_or_update_file_contents(
        "owner", "repo", "release.json", message="bump", content="e30K", sha="b" * 40, branch="feature"
    )
    assert isinstance(result.data, FileCommit)
    assert result.data.commit.sha == "c" * 40


async def test_create_or_update_file_contents_omits_optional_fields() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == {"message": "add", "content": "e30K"}
        return json_response(file_commit_payload(), status_code=201)

    client = make_client(httpx.MockTransport(handler))
    await client.create_or_update_file_contents("owner", "repo", "new.json", message="add", content="e30K")


@pytest.mark.parametrize("case", ENDPOINT_CALLS, ids=[case.id for case in ENDPOINT_CALLS])
async def test_endpoint_http_error_raises(case: EndpointCase) -> None:
    client = make_client(httpx.MockTransport(lambda r: httpx.Response(422)))
    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await case.call(client)
    assert exc_info.value.response.status_code == 422


@pytest.mark.parametrize("status_code", [401, 403])
@pytest.mark.parametrize("case", ENDPOINT_CALLS, ids=[case.id for case in ENDPOINT_CALLS])
async def test_endpoint_authentication_error_is_actionable(case: EndpointCase, status_code: int) -> None:
    client = make_client(httpx.MockTransport(lambda r: httpx.Response(status_code)))

    with pytest.raises(GitHubAuthenticationError, match="ddev config set github.token") as exc_info:
        await case.call(client)

    assert exc_info.value.response.status_code == status_code


@pytest.mark.parametrize("case", ENDPOINT_CALLS, ids=[case.id for case in ENDPOINT_CALLS])
async def test_endpoint_forwards_response_headers(case: EndpointCase) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        response = case.ok_response()
        response.headers["x-ratelimit-remaining"] = "42"
        return response

    client = make_client(httpx.MockTransport(handler))
    result = await case.call(client)
    assert result.headers["x-ratelimit-remaining"] == "42"


@pytest.mark.parametrize(
    ("status_code", "expectation"),
    [
        pytest.param(202, does_not_raise(), id="accepted"),
        pytest.param(409, does_not_raise(), id="already_terminal"),
        pytest.param(404, pytest.raises(httpx.HTTPStatusError), id="not_found"),
    ],
)
async def test_cancelling_a_run_that_already_finished_is_not_a_failure(
    status_code: int, expectation: AbstractContextManager[object]
):
    """GitHub answers 409 once a run is terminal, which is the state the caller asked for.

    Treating it as a failure would have the caller report a cleanup step as broken for doing nothing,
    and a run finishing between the decision to cancel it and the call is ordinary.
    """
    observer = RecordingObserver()
    client = AsyncGitHubClient(
        token=TOKEN, transport=httpx.MockTransport(lambda request: httpx.Response(status_code)), observer=observer
    )

    with expectation:
        await client.cancel_workflow_run("DataDog", "integrations-core", 123)

    assert len(observer.failures) == int(status_code == 404)
