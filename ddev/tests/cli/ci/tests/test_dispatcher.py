# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Tests for the Dispatcher: the bus that carries a plan from dispatch to published report."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from collections import Counter
from collections.abc import AsyncIterator
from io import StringIO
from pathlib import Path
from typing import Any

import httpx
import pytest

from ddev.cli.ci.dispatch_run import ResolvedRun
from ddev.cli.ci.dispatch_tests import run_summary
from ddev.cli.ci.tests import dispatcher as dispatcher_module
from ddev.cli.ci.tests import rate_limiting
from ddev.cli.ci.tests.dispatcher import (
    CANCELLED_RATE_LIMITS,
    Dispatcher,
    DispatcherOutcome,
    build_dispatcher,
    message_scope,
)
from ddev.cli.ci.tests.dispatcher_attributes import (
    PROTECTED_RUN_FIELDS,
    console_hidden_fields,
    log_tag_mapping,
    message_fields,
    run_fields,
)
from ddev.cli.ci.tests.dispatcher_config import DispatcherConfig, GitHubRetryConfig, RetryLimitsConfig
from ddev.cli.ci.tests.execution_metrics import ExecutionOutcome
from ddev.cli.ci.tests.messages import (
    BatchFinished,
    BatchProgressUpdate,
    TestBatch,
    UpdatePRComment,
)
from ddev.cli.ci.tests.pr_comment import (
    ALERT_RUNNING_NOTE,
    CANCELLED_HEADING,
    FAILED_HEADING,
    SHUTDOWN_ALERTS,
    TIMED_OUT_HEADING,
)
from ddev.cli.ci.tests.progress import DispatcherProgress, ExecutionState
from ddev.cli.ci.tests.status import Status
from ddev.cli.ci.tests.task_run_reporter import RunReporterOptions, TaskRunReporter
from ddev.cli.ci.tests.task_test_gatherer import TaskTestGatherer
from ddev.cli.ci.tests.task_test_runner import TaskTestRunner, TestRunnerOptions
from ddev.event_bus.exceptions import FatalProcessingError
from ddev.event_bus.orchestrator import BaseMessage
from ddev.event_bus.shutdown import ShutdownKind, ShutdownRequest
from ddev.monitoring import MonitoringRuntime, console_formatter
from ddev.monitoring.context import MonitorContext
from ddev.utils.github_async import AsyncGitHubClient, GitHubResponse
from ddev.utils.github_async.models import (
    ArtifactsList,
    IssueComment,
    WorkflowDispatchResult,
    WorkflowJobStatus,
    WorkflowRun,
)
from ddev.utils.github_async.observer import RequestObserver
from ddev.utils.github_async.retry import RetryPolicies, RetryPolicy
from ddev.utils.octo_sts import (
    ACTIONS_ID_TOKEN_REQUEST_TOKEN_ENV,
    ACTIONS_ID_TOKEN_REQUEST_URL_ENV,
    MINTED_AT_ENV,
    POLICY_ENV,
    SCOPE_ENV,
    OctoStsTokenProvider,
)
from ddev.utils.rate_limiting import BucketEvent, InstrumentedAsyncLimiter, RateLimitEvent
from tests.cli.ci.helpers import mock_job_result
from tests.cli.ci.tests.helpers import (
    attempt,
    batch_progress,
    invalid_response_error,
    job_progress,
    jobs_reported,
    make_batch,
    make_job,
    recording_runtime,
    timed_out_job,
)
from tests.helpers.github_async import (
    DEFAULT_COMMENT_ID,
    DEFAULT_DISPATCH_HTML_URL,
    FakeAsyncGitHubClient,
    make_artifacts_list,
    make_workflow_dispatch_result,
    make_workflow_job,
    make_workflow_jobs_list,
    make_workflow_run,
)
from tests.helpers.monitoring import RecordingJsonHandler, RecordingSink, projector_for

# Every test here runs a Dispatcher to completion, and `on_finalize` writes the run summary. Without
# this the reports land in the real job summary whenever the suite runs inside a workflow.
pytestmark = pytest.mark.usefixtures("step_summary")

CONTEXT = ResolvedRun(
    repository="DataDog/integrations-core",
    checkout_sha="merge-sha-mmm",
    head_sha="head-sha",
    head_branch="a-branch",
    all_targets=False,
    pr_number=42,
    base_branch="master",
    base_sha="base-sha",
)

TIMED_OUT = ShutdownRequest.timed_out(RuntimeError('the run reached its time limit'))


def build_bus(
    client: FakeAsyncGitHubClient,
    tmp_path: Path,
    batches: list[TestBatch],
    *,
    pr_number: int | None = 42,
    max_timeout: float = 30,
    monitoring: MonitoringRuntime | None = None,
) -> Dispatcher:
    """A Dispatcher over the three real tasks, so the subscriptions under test are production's."""
    if monitoring is None:
        monitoring = MonitoringRuntime()
    runner = TaskTestRunner(
        "test-runner",
        client,  # type: ignore[arg-type]
        TestRunnerOptions(
            owner=CONTEXT.owner,
            repo=CONTEXT.repo,
            workflow_id="test-batch.yml",
            ref="master",
            run_fields=run_fields(CONTEXT),
            concurrency_key=CONTEXT.concurrency_key,
            artifacts_base_path=tmp_path / "artifacts",
            poll_interval_seconds=0.0,
        ),
        artifact_client=client,  # type: ignore[arg-type]
        monitor=monitoring.component('test-runner'),
    )
    gatherer = TaskTestGatherer(
        "test-gatherer",
        tmp_path / "results",
        batches,
        monitor=monitoring.component('test-gatherer'),
    )
    reporter = TaskRunReporter(
        "run-reporter",
        client,  # type: ignore[arg-type]
        RunReporterOptions(owner=CONTEXT.owner, repo=CONTEXT.repo, pr_number=pr_number),
        monitor=monitoring.component('run-reporter'),
    )
    return Dispatcher(
        batches=batches,
        client=client,  # type: ignore[arg-type]
        runner=runner,
        gatherer=gatherer,
        reporter=reporter,
        max_timeout=max_timeout,
        grace_period=0.2,
        monitor=monitoring.component('dispatcher'),
        message_scope=message_scope(monitoring.context, batches),
    )


@pytest.fixture
def client(request) -> FakeAsyncGitHubClient:
    """A fake GitHub that completes every dispatched run with *conclusion*."""
    conclusion = getattr(request, "param", "success")
    fake = FakeAsyncGitHubClient()
    fake.mock_response(
        "get_workflow_run",
        make_workflow_run(name="test-batch", conclusion=conclusion),
    )
    fake.mock_response("list_workflow_run_artifacts", make_artifacts_list())
    return fake


def test_a_batch_travels_from_dispatch_to_the_pull_request_comment(client, tmp_path):
    """The wiring assertion: one batch in, and its result reaches the comment.

    It fails if any of the three subscriptions is wrong, because each message is only produced by
    the task that consumes the one before it.
    """
    job = make_job()
    mock_job_result(client, job, "success")
    dispatcher = build_bus(client, tmp_path, [make_batch(job)])

    dispatcher.run()

    dispatches = client.calls_to("create_workflow_dispatch")
    assert len(dispatches) == 1
    assert dispatches[0].kwargs["workflow_id"] == "test-batch.yml"
    assert dispatches[0].kwargs["ref"] == "master"
    assert dispatches[0].kwargs["inputs"]["batch_id"] == "batch-01"
    assert dispatches[0].kwargs["inputs"]["checkout_sha"] == "merge-sha-mmm"
    # Keyed on the PR rather than the immutable merge SHA, so a new revision cancels the old batches.
    assert dispatches[0].kwargs["inputs"]["concurrency_key"] == "pr-42"

    # The initial plan and the final collected result both reach the same comment.
    created = client.calls_to("create_issue_comment")
    edited = client.calls_to("update_issue_comment")
    assert len(created) == 1
    assert created[0].kwargs["issue_number"] == 42
    assert edited
    assert jobs_reported(created[0].kwargs["body"]) == 0
    assert jobs_reported(edited[-1].kwargs["body"]) == 1

    outcome = dispatcher.outcome
    assert outcome is not None
    assert outcome.execution_outcome is ExecutionOutcome.PASSED
    assert outcome.progress.done
    assert outcome.progress.passed == 1


def test_dispatcher_assembly_routes_artifact_requests_to_the_artifact_tier(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    events: list[RateLimitEvent] = []
    requests: dict[str, str] = {}
    requests_sent: Counter[str] = Counter()
    job = make_job()
    run_url = "https://github.com/DataDog/integrations-core/actions/runs/123"

    def handle(request: httpx.Request) -> httpx.Response:
        bucket = next(event for event in reversed(events) if isinstance(event, BucketEvent))
        requests[request.url.path] = bucket.name
        requests_sent[request.url.path] += 1
        if request.url.path.endswith("/dispatches"):
            return httpx.Response(
                200,
                json=make_workflow_dispatch_result(
                    workflow_run_id=123, run_url=str(request.url), html_url=run_url
                ).model_dump(mode="json"),
            )
        if request.url.path.endswith("/artifacts"):
            return httpx.Response(200, json=make_artifacts_list().model_dump(mode="json"))
        if request.url.path.endswith("/jobs"):
            return httpx.Response(
                200,
                json=make_workflow_jobs_list([make_workflow_job(name=job.name)]).model_dump(mode="json"),
            )
        assert request.url.path == "/repos/DataDog/integrations-core/actions/runs/123"
        return httpx.Response(200, json=make_workflow_run(html_url=run_url).model_dump(mode="json"))

    def make_client(
        token: str,
        *,
        rate_limiter: InstrumentedAsyncLimiter,
        logger: logging.Logger | None = None,
        observer: RequestObserver | None = None,
        **kwargs: Any,
    ) -> AsyncGitHubClient:
        return AsyncGitHubClient(
            token,
            rate_limiter=rate_limiter,
            logger=logger,
            observer=observer,
            transport=httpx.MockTransport(handle),
            **kwargs,
        )

    monkeypatch.setattr("ddev.utils.github_async.AsyncGitHubClient", make_client)
    monkeypatch.setattr(rate_limiting, "event_logger", lambda _: events.append)
    sink = RecordingSink()
    monitoring = MonitoringRuntime(metrics_sink=sink)
    dispatcher = build_dispatcher(
        batches=[make_batch(job)],
        run=CONTEXT.model_copy(update={"pr_number": None}),
        config=DispatcherConfig(grace_period_seconds=0.1, global_timeout_seconds=5),
        token="test-token",
        artifacts_path=tmp_path / "artifacts",
        output_path=tmp_path / "results",
        monitoring=monitoring,
    )

    dispatcher.run()

    assert dispatcher.outcome.progress.done
    prefix = "/repos/DataDog/integrations-core/actions/runs/123"
    assert requests[f"{prefix}/artifacts"] == "artifacts"
    assert requests[f"{prefix}/jobs"] == "default"
    assert requests[prefix] == "default"
    # Both tiers report through the Dispatcher: one attempt per request the transport answered.
    assert len(sink.records_named("requests.count")) == sum(requests_sent.values())


def test_build_dispatcher_passes_configured_github_retry_policies(
    client: FakeAsyncGitHubClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    retries = GitHubRetryConfig(safe=RetryLimitsConfig(attempts=5), mutating=RetryLimitsConfig(attempts=1))
    captured: list[RetryPolicies | None] = []

    def make_client(token: str, *, retry_policies: RetryPolicies | None = None, **kwargs: Any) -> FakeAsyncGitHubClient:
        captured.append(retry_policies)
        return client

    monkeypatch.setattr("ddev.utils.github_async.AsyncGitHubClient", make_client)
    build_dispatcher(
        batches=[make_batch(make_job())],
        run=CONTEXT,
        config=DispatcherConfig(github_retries=retries),
        token="static-token",
        artifacts_path=tmp_path / "artifacts",
        output_path=tmp_path / "results",
        monitoring=MonitoringRuntime(),
    )

    assert captured == [retries.to_policies()]


@pytest.mark.parametrize("opted_in", [True, False], ids=["opted_in", "not_opted_in"])
def test_build_dispatcher_wires_the_opted_in_token_provider(
    client: FakeAsyncGitHubClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opted_in: bool
):
    """The workflow's opt-in must reach the client, or a long run rides a one-hour token."""
    captured: dict[str, Any] = {}

    def make_client(token: str, *, rate_limiter: Any = None, **kwargs: Any) -> FakeAsyncGitHubClient:
        captured.update(kwargs)
        return client

    monkeypatch.setattr("ddev.utils.github_async.AsyncGitHubClient", make_client)
    for name in (
        SCOPE_ENV,
        POLICY_ENV,
        ACTIONS_ID_TOKEN_REQUEST_URL_ENV,
        ACTIONS_ID_TOKEN_REQUEST_TOKEN_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    if opted_in:
        monkeypatch.setenv(SCOPE_ENV, "DataDog/integrations-core")
        monkeypatch.setenv(POLICY_ENV, "self.test-dispatch")
        monkeypatch.setenv(ACTIONS_ID_TOKEN_REQUEST_URL_ENV, "https://actions.example/oidc")
        monkeypatch.setenv(ACTIONS_ID_TOKEN_REQUEST_TOKEN_ENV, "oidc-bearer")
        monkeypatch.setenv(MINTED_AT_ENV, str(time.time()))

    build_dispatcher(
        batches=[make_batch(make_job())],
        run=CONTEXT,
        config=DispatcherConfig(grace_period_seconds=0.1, global_timeout_seconds=5),
        token="static-token",
        artifacts_path=tmp_path / "artifacts",
        output_path=tmp_path / "results",
        monitoring=MonitoringRuntime(),
    )

    if opted_in:
        assert isinstance(captured["token_provider"], OctoStsTokenProvider)
        assert asyncio.run(captured["token_provider"]()) == "static-token"
    else:
        assert captured["token_provider"] is None


def test_progress_reaches_the_comment_before_artifact_collection_finishes(
    client: FakeAsyncGitHubClient, tmp_path: Path
):
    job = make_job()
    mock_job_result(client, job, "success")
    dispatcher = build_bus(client, tmp_path, [make_batch(job)])
    collecting_reported = asyncio.Event()
    collection_released = False
    update_comment = client.update_issue_comment
    list_artifacts = client.list_workflow_run_artifacts

    async def record_comment(
        owner: str, repo: str, comment_id: int, body: str, **kwargs: Any
    ) -> GitHubResponse[IssueComment]:
        result = await update_comment(owner, repo, comment_id, body, **kwargs)
        # The chip the batch strip draws while a batch's results are still being collected.
        if "📥" in body:
            collecting_reported.set()
        return result

    async def collect_after_reporting(*args: Any, **kwargs: Any) -> AsyncIterator[GitHubResponse[ArtifactsList]]:
        nonlocal collection_released
        async with asyncio.timeout(3):
            await collecting_reported.wait()
        collection_released = True
        async for page in list_artifacts(*args, **kwargs):
            yield page

    client.update_issue_comment = record_comment
    client.list_workflow_run_artifacts = collect_after_reporting

    dispatcher.run()

    assert collection_released
    assert dispatcher.outcome.progress.done
    assert dispatcher.outcome.final_report_published


@pytest.mark.parametrize("client", ["failure"], indirect=True)
def test_a_failed_batch_is_a_test_failure(client, tmp_path):
    job = make_job()
    mock_job_result(client, job, "failure")
    dispatcher = build_bus(client, tmp_path, [make_batch(job)])

    dispatcher.run()

    outcome = dispatcher.outcome
    assert outcome is not None
    assert outcome.execution_outcome is ExecutionOutcome.TESTS_FAILED
    assert outcome.progress.failed == 1


@pytest.mark.parametrize(
    ("batches", "expected"),
    [
        pytest.param(
            [batch_progress("batch-01", job_progress(attempt(Status.FAILURE)), status=Status.SUCCESS)],
            ExecutionOutcome.TESTS_FAILED,
            id="failed-job-in-a-passing-batch",
        ),
        pytest.param(
            [
                batch_progress("batch-01", job_progress(attempt()), status=Status.FAILURE),
                batch_progress(
                    "batch-02", job_progress(attempt(Status.CANCELLED), target="kafka"), status=Status.CANCELLED
                ),
            ],
            ExecutionOutcome.TESTS_FAILED,
            id="failed-batch-outranks-a-cancelled-one",
        ),
        pytest.param(
            [batch_progress("batch-01", job_progress(attempt(Status.FAILURE)), status=Status.CANCELLED)],
            ExecutionOutcome.CANCELLED,
            id="failed-job-inside-a-cancelled-batch",
        ),
        pytest.param(
            [batch_progress("batch-01", job_progress(attempt(Status.CANCELLED)), status=Status.CANCELLED)],
            ExecutionOutcome.CANCELLED,
            id="cancelled-batch-alone",
        ),
    ],
)
def test_a_failed_batch_outranks_a_cancelled_one(batches: list, expected: ExecutionOutcome):
    """A real failure keeps the run `tests-failed`; a cancelled batch's failed jobs are discarded."""
    outcome = DispatcherOutcome(
        progress=DispatcherProgress(batches=tuple(batches), done=True), final_report_published=True
    )

    assert outcome.execution_outcome is expected


@pytest.mark.parametrize("client", ["cancelled"], indirect=True)
def test_a_batch_timed_out_by_its_job_fails_the_run(client, tmp_path):
    """A run cancelled because a job hit its timeout is a failure, not a cancellation."""
    job = make_job()
    client.mock_response("list_workflow_jobs", make_workflow_jobs_list([timed_out_job(job.name)]))
    dispatcher = build_bus(client, tmp_path, [make_batch(job)])

    dispatcher.run()

    outcome = dispatcher.outcome
    assert outcome is not None
    assert outcome.execution_outcome is ExecutionOutcome.TESTS_FAILED
    assert outcome.progress.failed == 1
    assert outcome.progress.cancelled == 0
    assert CANCELLED_HEADING not in client.last_call("update_issue_comment").kwargs["body"]


def test_a_test_failure_that_could_not_be_reported_fails_the_run(client, tmp_path):
    job = make_job()
    mock_job_result(client, job, "failure")
    for method in ("update_issue_comment", "create_issue_comment", "list_issue_comments"):
        client.mock_response(method, RuntimeError("the comment API is down"))
    dispatcher = build_bus(client, tmp_path, [make_batch(job)])

    dispatcher.run()

    outcome = dispatcher.outcome
    assert outcome is not None
    assert outcome.progress.failed == 1
    assert not outcome.final_report_published
    assert outcome.execution_outcome is ExecutionOutcome.FAILED


def test_missing_final_job_metadata_is_resolved_from_the_run_conclusion(client: FakeAsyncGitHubClient, tmp_path: Path):
    """A successful run clears a job whose final listing failed, since GitHub fails a run with a failed job."""
    job = make_job()
    client.mock_response(
        "get_workflow_run",
        make_workflow_run(status="in_progress", html_url="https://github.com/o/r/actions/runs/123"),
        once=True,
    )
    client.mock_response(
        "list_workflow_jobs",
        make_workflow_jobs_list([make_workflow_job(name=job.name, status=WorkflowJobStatus.IN_PROGRESS)]),
        once=True,
    )
    client.mock_response("list_workflow_jobs", RuntimeError("Final job metadata unavailable"))
    dispatcher = build_bus(client, tmp_path, [make_batch(job)])

    dispatcher.run()

    assert dispatcher.outcome.progress.done
    assert dispatcher.outcome.progress.passed == 1
    assert dispatcher.outcome.execution_outcome is ExecutionOutcome.PASSED


def test_the_report_is_written_to_the_run_summary(client, tmp_path, step_summary):
    """A run with no pull request has the run summary as its only report."""
    job = make_job()
    mock_job_result(client, job, "success")
    dispatcher = build_bus(client, tmp_path, [make_batch(job)], pr_number=None)

    dispatcher.run()

    client.assert_not_called("create_issue_comment")
    assert jobs_reported(step_summary.read_text(encoding="utf-8")) == 1


# Cancellation tests send a real SIGINT to their own process, which needs two things every time.
# On Windows no handler can be installed, and `os.kill` with a signal other than `CTRL_*` calls
# `TerminateProcess`, so the pytest process would die rather than the test failing. And an escaped
# `KeyboardInterrupt` aborts the session, taking every test after it. Both live here so a new
# cancellation test gets them by construction.
requires_signals = pytest.mark.skipif(sys.platform == "win32", reason="The Dispatcher only runs on Linux CI runners")


def run_cancelled_by_sigint(dispatcher: Dispatcher, client: FakeAsyncGitHubClient) -> None:
    """Run *dispatcher* to completion, signalling it once it has a dispatched run to clean up.

    The signal goes out from inside `get_workflow_run`, the first call after a run is recorded in
    flight, so the run's handlers are already installed and there is something for the cleanup to
    find.
    """
    got_workflow_run = client.get_workflow_run

    async def cancel_once_a_run_is_in_flight(*args, **kwargs):
        response = await got_workflow_run(*args, **kwargs)
        os.kill(os.getpid(), signal.SIGINT)
        return response

    client.get_workflow_run = cancel_once_a_run_is_in_flight  # type: ignore[method-assign]

    try:
        dispatcher.run()
    except KeyboardInterrupt:  # pragma: no cover - only if the run installed no handler
        # Reported rather than left to propagate, which would abort the whole session instead of
        # failing this test.
        pytest.fail("SIGINT reached the interpreter: the run handled no cancellation signal")


def a_run_that_never_finishes(client: FakeAsyncGitHubClient) -> None:
    """Keep every dispatched run `in_progress`, so a batch is still polling when the signal lands."""
    client.mock_response(
        "get_workflow_run",
        make_workflow_run(name="test-batch", status="in_progress"),
    )


@requires_signals
def test_a_cancelled_run_reports_itself_and_stops_the_work_it_started(client, tmp_path, step_summary):
    """A cancelled job gets about ten seconds before it is killed, and must not go quietly.

    The two things only this process can do still happen: say so on the pull request, and cancel the
    workflow runs it started.
    """
    dispatcher = build_bus(client, tmp_path, [make_batch(make_job())])
    a_run_that_never_finishes(client)

    run_cancelled_by_sigint(dispatcher, client)

    assert dispatcher.cancelled
    # The cleanup competes with a ~10s kill using a bucket the run has been spending all along, so
    # without this it is paced for a run that still had its whole window ahead of it.
    assert client.last_call("enter_shutdown_mode").kwargs == {"rate_limits": CANCELLED_RATE_LIMITS}
    # The initial plan already created the comment, so the cancelled report edits that one.
    assert CANCELLED_HEADING in client.last_call("update_issue_comment").kwargs["body"]
    assert [call.kwargs["run_id"] for call in client.calls_to("cancel_workflow_run")] == [123]
    # The run page is rendered from the same report, so it cannot claim the run is still going.
    assert CANCELLED_HEADING.removeprefix("## ") in step_summary.read_text(encoding="utf-8")

    outcome = dispatcher.outcome
    assert outcome is not None
    assert outcome.execution_outcome is ExecutionOutcome.CANCELLED
    assert outcome.shutdown is not None
    assert outcome.shutdown.kind is ShutdownKind.CANCELLED


def test_a_timed_out_run_reports_itself_and_cancels_what_it_started(
    client: FakeAsyncGitHubClient, tmp_path: Path, step_summary: Path
):
    """A timeout produces a terminal report and requests cancellation of unfinished runs."""
    dispatcher = build_bus(client, tmp_path, [make_batch(make_job())], max_timeout=0.5)
    a_run_that_never_finishes(client)

    dispatcher.run()

    outcome = dispatcher.outcome
    assert outcome is not None
    assert outcome.execution_outcome is ExecutionOutcome.TIMED_OUT
    assert not dispatcher.cancelled
    assert outcome.shutdown is not None
    assert outcome.shutdown.kind is ShutdownKind.TIMED_OUT
    assert len(client.calls_to("enter_shutdown_mode")) == 1
    assert client.last_call("enter_shutdown_mode").kwargs == {"rate_limits": CANCELLED_RATE_LIMITS}
    assert [call.kwargs["run_id"] for call in client.calls_to("cancel_workflow_run")] == [123]
    terminal_body = client.last_call("update_issue_comment").kwargs["body"]
    assert TIMED_OUT_HEADING in terminal_body
    # A deadline explains itself, so the terminal alert is one sentence and carries no reason.
    assert SHUTDOWN_ALERTS[ShutdownKind.TIMED_OUT] in terminal_body
    assert "max_timeout" not in terminal_body
    assert "Dispatcher tests: in progress" not in terminal_body
    assert ALERT_RUNNING_NOTE not in terminal_body
    assert TIMED_OUT_HEADING.removeprefix("## ") in step_summary.read_text(encoding="utf-8")


def stop_from_inside_the_run(
    dispatcher: Dispatcher, client: FakeAsyncGitHubClient, *, request: ShutdownRequest
) -> None:
    """Request a shutdown once a remote run is tracked."""
    got_workflow_run = client.get_workflow_run

    async def stop_once_a_run_is_in_flight(
        owner: str, repo: str, run_id: int, *, retry: RetryPolicy | None = None
    ) -> GitHubResponse[WorkflowRun]:
        response = await got_workflow_run(owner, repo, run_id, retry=retry)
        dispatcher.request_shutdown(request)
        return response

    client.get_workflow_run = stop_once_a_run_is_in_flight  # type: ignore[method-assign]

    dispatcher.run()


def dispatched_run(run_id: int) -> WorkflowDispatchResult:
    return make_workflow_dispatch_result(
        workflow_run_id=run_id,
        run_url=f"https://api.github.com/repos/o/r/actions/runs/{run_id}",
        html_url=f"https://github.com/o/r/actions/runs/{run_id}",
    )


def running_run(run_id: int) -> WorkflowRun:
    return make_workflow_run(
        id=run_id,
        name="test-batch",
        status="in_progress",
        html_url=f"https://github.com/o/r/actions/runs/{run_id}",
    )


@pytest.mark.parametrize("shutdown_mode_fails", [False, True], ids=["shutdown-ok", "shutdown-fails"])
def test_a_fatal_response_failure_cancels_every_dispatched_run(
    client: FakeAsyncGitHubClient,
    tmp_path: Path,
    step_summary: Path,
    shutdown_mode_fails: bool,
):
    """A bad live jobs response stops polling and requests cancellation of every unfinished run."""
    client.mock_response("create_workflow_dispatch", dispatched_run(123), once=True)
    client.mock_response("create_workflow_dispatch", dispatched_run(456), once=True)
    client.mock_response("get_workflow_run", running_run(123), run_id=123)
    client.mock_response("get_workflow_run", running_run(456), run_id=456)
    client.mock_response("list_workflow_jobs", make_workflow_jobs_list(), run_id=123)
    client.mock_response("list_workflow_jobs", invalid_response_error(), run_id=456)
    if shutdown_mode_fails:
        client.mock_response("enter_shutdown_mode", RuntimeError("shutdown mode is broken"))
    batches = [
        make_batch(make_job()),
        make_batch(make_job("job-2"), batch_id="batch-02"),
    ]
    dispatcher = build_bus(client, tmp_path, batches)

    with pytest.raises(FatalProcessingError, match="batch-02") as exc_info:
        dispatcher.run()

    assert "run 456" in str(exc_info.value)
    assert len(client.calls_to("enter_shutdown_mode")) == 1
    assert client.last_call("enter_shutdown_mode").kwargs == {"rate_limits": CANCELLED_RATE_LIMITS}
    assert sorted(call.kwargs["run_id"] for call in client.calls_to("cancel_workflow_run")) == [123, 456]
    assert not dispatcher.cancelled
    for call in client.calls_to("update_issue_comment"):
        assert CANCELLED_HEADING not in call.kwargs["body"]
    terminal_body = client.last_call("update_issue_comment").kwargs["body"]
    assert FAILED_HEADING in terminal_body
    assert "Dispatcher tests: in progress" not in terminal_body
    assert ALERT_RUNNING_NOTE not in terminal_body
    assert "listing workflow jobs (batch batch-02, run 456)" in terminal_body
    summary = step_summary.read_text(encoding="utf-8")
    assert FAILED_HEADING in summary
    assert "listing workflow jobs (batch batch-02, run 456)" in summary
    outcome = dispatcher.outcome
    assert outcome is not None
    assert not outcome.progress.done
    assert outcome.execution_outcome is ExecutionOutcome.FAILED


def test_a_programmatic_stop_goes_through_the_same_path_as_a_signal(
    client: FakeAsyncGitHubClient, tmp_path: Path, step_summary: Path
):
    """A programmatic stop reports and cleans up without receiving an OS signal."""
    dispatcher = build_bus(client, tmp_path, [make_batch(make_job())])
    a_run_that_never_finishes(client)

    stop_from_inside_the_run(dispatcher, client, request=ShutdownRequest.cancelled())

    assert dispatcher.cancelled
    assert client.last_call("enter_shutdown_mode").kwargs == {"rate_limits": CANCELLED_RATE_LIMITS}
    assert CANCELLED_HEADING in client.last_call("update_issue_comment").kwargs["body"]
    assert [call.kwargs["run_id"] for call in client.calls_to("cancel_workflow_run")] == [123]
    assert CANCELLED_HEADING.removeprefix("## ") in step_summary.read_text(encoding="utf-8")


def test_a_comment_write_failure_does_not_prevent_remote_cancellation(
    client: FakeAsyncGitHubClient, tmp_path: Path, step_summary: Path
):
    """A failed comment write does not prevent remote cancellation or the terminal step summary."""
    dispatcher = build_bus(client, tmp_path, [make_batch(make_job())])
    a_run_that_never_finishes(client)
    for method in ("update_issue_comment", "create_issue_comment", "list_issue_comments"):
        client.mock_response(method, RuntimeError("the comment API is down"))

    stop_from_inside_the_run(dispatcher, client, request=ShutdownRequest.cancelled())

    assert [call.kwargs["run_id"] for call in client.calls_to("cancel_workflow_run")] == [123]
    assert CANCELLED_HEADING.removeprefix("## ") in step_summary.read_text(encoding="utf-8")
    outcome = dispatcher.outcome
    assert outcome is not None
    assert outcome.execution_outcome is ExecutionOutcome.CANCELLED


def test_a_cancelled_run_reports_its_unfinished_work_as_cancelled(client: FakeAsyncGitHubClient, tmp_path: Path):
    """A cancelled run reports its unfinished work as cancelled, never incomplete or failed."""
    monitoring, sink = recording_runtime()
    dispatcher = build_bus(client, tmp_path, [make_batch(make_job())], monitoring=monitoring)
    a_run_that_never_finishes(client)

    stop_from_inside_the_run(dispatcher, client, request=ShutdownRequest.cancelled())

    run_summary(
        monitoring.component('dispatcher'),
        started=time.monotonic(),
        outcome=dispatcher.outcome.execution_outcome,
        dispatcher=dispatcher,
    )

    assert [record.value for record in sink.records_named('runs.count')] == [1]
    assert [record.value for record in sink.records_named('runs.cancelled')] == [1]
    assert [record.value for record in sink.records_named('runs.failed')] == [0]
    assert [record.value for record in sink.records_named('batches.cancelled')] == [1]
    assert [record.value for record in sink.records_named('batches.failed')] == [0]
    assert [record.value for record in sink.records_named('jobs.cancelled')] == [1]
    assert [record.value for record in sink.records_named('jobs.failed')] == [0]
    assert sink.records_named('jobs.incomplete') == []


@pytest.mark.parametrize("cancelled", [False, True], ids=["gathered", "cancelled-shutdown"])
def test_a_jobs_dimensions_stay_identical_from_launch_to_terminal_accounting(
    client: FakeAsyncGitHubClient, tmp_path: Path, cancelled: bool
):
    """The launch, gathering and shutdown accounting of one job share their metric dimensions.

    The launch and the gatherer's outcome counters are emitted inside a message scope, while the
    shutdown accounting runs outside one, so a scope field marked as a metric tag would split the
    job's series between the run and its terminal accounting.
    """
    monitoring, sink = recording_runtime()
    job = make_job()
    dispatcher = build_bus(client, tmp_path, [make_batch(job)], monitoring=monitoring)
    if cancelled:
        a_run_that_never_finishes(client)
        stop_from_inside_the_run(dispatcher, client, request=ShutdownRequest.cancelled())
    else:
        # The listing never answers, so the job's outcome is resolved from the run's conclusion at gathering.
        client.mock_response('list_workflow_jobs', RuntimeError('Final job metadata unavailable'))
        dispatcher.run()

    terminal = 'jobs.cancelled' if cancelled else 'jobs.passed'
    # A cancelled shutdown counts the outstanding work as cancelled; a completed one flags nothing.
    names = ('jobs.count', terminal) if cancelled else ('jobs.count', terminal, 'jobs.incomplete')
    records = {name: next(record for record in sink.records_named(name)) for name in names}
    # The runner counts the launch, the gatherer the outcome and the shutdown accounting.
    components = {record.tags['dispatcher.component'] for record in records.values()}
    assert components == {'test-runner', 'test-gatherer'}
    shared = {
        tuple(sorted((key, value) for key, value in record.tags.items() if key != 'dispatcher.component'))
        for record in records.values()
    }
    assert len(shared) == 1


def test_a_timed_out_run_is_counted_only_as_timed_out_with_its_jobs_incomplete(
    client: FakeAsyncGitHubClient, tmp_path: Path
):
    monitoring, sink = recording_runtime()
    dispatcher = build_bus(client, tmp_path, [make_batch(make_job())], max_timeout=0.5, monitoring=monitoring)
    a_run_that_never_finishes(client)

    dispatcher.run()

    run_summary(
        monitoring.component('dispatcher'),
        started=time.monotonic(),
        outcome=dispatcher.outcome.execution_outcome,
        dispatcher=dispatcher,
    )

    assert [record.value for record in sink.records_named('runs.count')] == [1]
    assert [record.value for record in sink.records_named('runs.timed_out')] == [1]
    assert [record.value for record in sink.records_named('runs.failed')] == [0]
    assert [record.value for record in sink.records_named('runs.cancelled')] == [0]
    assert [record.value for record in sink.records_named('jobs.incomplete')] == [1]
    assert sink.records_named('jobs.failed') == []


@pytest.mark.parametrize('stopped', [False, True], ids=['completed', 'timed-out'])
def test_accounting_errors_allow_final_reporting_and_remote_cleanup(
    client: FakeAsyncGitHubClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopped: bool
):
    handler = RecordingJsonHandler()
    monitoring = MonitoringRuntime(console_handler=handler)
    job = make_job()
    dispatcher = build_bus(client, tmp_path, [make_batch(job)], monitoring=monitoring)

    # The incomplete flag is the shutdown accounting's own emission, so failing it leaves the run
    # itself untouched.
    metrics = dispatcher._gatherer.monitor.metrics
    real_count = metrics.count

    def fail_incomplete(name: str, value: float, **tags: Any) -> None:
        if name == 'jobs.incomplete':
            raise ValueError('Cannot count incomplete jobs')
        real_count(name, value, **tags)

    monkeypatch.setattr(metrics, 'count', fail_incomplete)
    if stopped:
        a_run_that_never_finishes(client)
        stop_from_inside_the_run(dispatcher, client, request=TIMED_OUT)
    else:
        mock_job_result(client, job, 'success')
        dispatcher.run()

    outcome = dispatcher.outcome
    assert outcome is not None
    assert outcome.execution_outcome is (ExecutionOutcome.TIMED_OUT if stopped else ExecutionOutcome.PASSED)
    if stopped:
        assert TIMED_OUT_HEADING in client.last_call('update_issue_comment').kwargs['body']
    else:
        assert outcome.final_report_published
    assert [call.kwargs['run_id'] for call in client.calls_to('cancel_workflow_run')] == ([123] if stopped else [])
    [error] = [event for event in handler.events if event['event'] == 'Failed to report unfinished work']
    assert error['level'] == 'error'
    assert error['component'] == 'test-gatherer'
    assert 'Cannot count incomplete jobs' in error['exception']


def test_a_cleanup_failure_keeps_the_collected_accounting(
    client: FakeAsyncGitHubClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monitoring, sink = recording_runtime()
    dispatcher = build_bus(client, tmp_path, [make_batch(make_job())], monitoring=monitoring)
    a_run_that_never_finishes(client)

    async def fail_cleanup(request: ShutdownRequest) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(dispatcher, '_shutdown_cleanup', fail_cleanup)

    with pytest.raises(asyncio.CancelledError):
        stop_from_inside_the_run(dispatcher, client, request=TIMED_OUT)

    assert dispatcher.outcome is None
    assert [record.value for record in sink.records_named('jobs.count')] == [1]
    assert [record.value for record in sink.records_named('jobs.incomplete')] == [1]


def test_shutdown_before_progress_counts_only_launched_jobs(client: FakeAsyncGitHubClient, tmp_path: Path):
    monitoring, sink = recording_runtime()
    a_run_that_never_finishes(client)
    batches = [
        make_batch(make_job('j1')),
        make_batch(make_job('j2', target='kafka'), batch_id='batch-02'),
    ]
    dispatcher = build_bus(client, tmp_path, batches, monitoring=monitoring)

    stop_from_inside_the_run(dispatcher, client, request=TIMED_OUT)

    assert dispatcher.outcome is not None
    assert {batch.state for batch in dispatcher.outcome.progress.batches} == {ExecutionState.PLANNED}
    assert [record.value for record in sink.records_named('batches.count')] == [1]
    launched = [record.tags['dispatcher.batch.job.target'] for record in sink.records_named('jobs.count')]
    assert launched == ['ntp']
    incomplete = [
        (record.value, record.tags['dispatcher.batch.job.target']) for record in sink.records_named('jobs.incomplete')
    ]
    assert incomplete == [(1, 'ntp')]


@requires_signals
def test_a_run_still_winds_down_when_shutdown_mode_cannot_be_entered(client, tmp_path):
    """The signal handler's own failures are invisible: the loop logs them and the next signal, which
    finds the run already cancelling, returns without retrying. So the stop cannot be left downstream
    of anything that might raise, or the run waits to be killed instead of winding down.
    """
    dispatcher = build_bus(client, tmp_path, [make_batch(make_job())])
    a_run_that_never_finishes(client)
    client.mock_response("enter_shutdown_mode", RuntimeError("the limiter is not what we think it is"))

    start = time.perf_counter()
    run_cancelled_by_sigint(dispatcher, client)
    elapsed = time.perf_counter() - start

    # The bus's own timeout is 30s, so anything near it means the stop never arrived.
    assert elapsed < 5
    assert [call.kwargs["run_id"] for call in client.calls_to("cancel_workflow_run")] == [123]


class ObservingGatherer(TaskTestGatherer):
    def process_message(self, message: BatchFinished | BatchProgressUpdate) -> None:
        self.monitor.metrics.count("observed", tags={"tag": message.batch_id})
        super().process_message(message)


@pytest.mark.parametrize(
    ('run', 'tags', 'fields'),
    [
        pytest.param(
            CONTEXT,
            (),
            {
                'team': 'agent-integrations',
                'repo': 'DataDog/integrations-core',
                'repository_url': 'https://github.com/datadog/integrations-core',
                'head_sha': 'head-sha',
                'head_branch': 'a-branch',
                'head_tag': None,
                'checkout_sha': 'merge-sha-mmm',
                'is_fork': False,
                'pr_number': 42,
                'context': 'pr',
                'base_branch': 'master',
                'base_sha': 'base-sha',
            },
            id='pull-request',
        ),
        pytest.param(
            CONTEXT.model_copy(
                update={
                    'pr_number': None,
                    'checkout_sha': 'a-master-sha',
                    'head_sha': 'a-master-sha',
                    'head_branch': 'master',
                    'base_branch': None,
                    'base_sha': None,
                }
            ),
            (),
            {
                'team': 'agent-integrations',
                'repo': 'DataDog/integrations-core',
                'repository_url': 'https://github.com/datadog/integrations-core',
                'head_sha': 'a-master-sha',
                'head_branch': 'master',
                'head_tag': None,
                'checkout_sha': 'a-master-sha',
                'pr_number': None,
                'base_branch': None,
                'base_sha': None,
                'is_fork': False,
                'context': 'master',
            },
            id='default-branch',
        ),
        pytest.param(
            CONTEXT,
            (
                'repo:sneaky/repo',
                'head_sha:sneaky',
                'head_branch:sneaky',
                'checkout_sha:sneaky',
                'base_sha:sneaky',
                'base_branch:sneaky',
                'pr_number:999',
                'context:sneaky',
                'team:platform',
            ),
            {
                'team': 'agent-integrations',
                'repo': 'DataDog/integrations-core',
                'repository_url': 'https://github.com/datadog/integrations-core',
                'head_sha': 'head-sha',
                'head_branch': 'a-branch',
                'head_tag': None,
                'checkout_sha': 'merge-sha-mmm',
                'is_fork': False,
                'pr_number': 42,
                'context': 'pr',
                'base_branch': 'master',
                'base_sha': 'base-sha',
            },
            id='caller-tags',
        ),
        pytest.param(
            CONTEXT.model_copy(update={'pr_number': None, 'context': 'release'}),
            ('context:sneaky',),
            {
                'team': 'agent-integrations',
                'context': 'release',
                'repo': 'DataDog/integrations-core',
                'repository_url': 'https://github.com/datadog/integrations-core',
                'head_sha': 'head-sha',
                'head_branch': 'a-branch',
                'head_tag': None,
                'checkout_sha': 'merge-sha-mmm',
                'pr_number': None,
                'is_fork': False,
                'base_branch': 'master',
                'base_sha': 'base-sha',
            },
            id='run-context',
        ),
    ],
)
def test_run_fields(run, tags, fields):
    assert run_fields(run, tags=tags) == fields


def test_non_pr_runtime_events_carry_the_resolved_custom_context():
    handler = RecordingJsonHandler()
    monitoring = MonitoringRuntime(protected_fields=PROTECTED_RUN_FIELDS)
    monitoring.add_log_handler(handler)
    monitoring.set_run_fields(pr_number='999', base_branch='caller-base', base_sha='caller-sha')
    run = CONTEXT.model_copy(update={'pr_number': None, 'base_branch': None, 'base_sha': None, 'context': 'test-agent'})

    monitoring.set_run_fields(**run_fields(run))
    monitoring.component('dispatcher').logger.info('Resolved run')

    [event] = handler.events
    assert event['context'] == 'test-agent'
    assert event['pr_number'] is None
    assert event['base_branch'] is None
    assert event['base_sha'] is None
    rendered = log_tag_mapping(event)
    assert rendered['dispatcher.context'] == 'test-agent'
    assert 'dispatcher.pr.number' not in rendered
    assert 'dispatcher.base_branch' not in rendered
    assert 'dispatcher.base_sha' not in rendered


def test_message_fields_carry_batch_identity_only_where_a_message_has_one():
    batch = make_batch()
    progress = BatchProgressUpdate(
        id="progress",
        batch_id=batch.batch_id,
        run_id=123,
        workflow_url="https://example.com/run/123",
        state=ExecutionState.RUNNING,
        sequence=1,
    )
    finished = BatchFinished(
        id="finished",
        batch_id=batch.batch_id,
        status=Status.SUCCESS,
        run_id=123,
        workflow_url="https://example.com/run/123",
        artifacts_path="a-path",
    )
    report = UpdatePRComment(id="report", revision=0, progress=DispatcherProgress(batches=(), done=True))

    assert message_fields(batch) == {"batch_id": "batch-01"}
    assert message_fields(progress) == {"batch_id": "batch-01", "run_id": 123}
    assert message_fields(finished) == {"batch_id": "batch-01", "run_id": 123}
    # Aggregate reports must not inherit the batch that happened to trigger them.
    assert message_fields(report) == {}


def test_the_shared_runtime_is_wired_through_build_dispatcher(client, tmp_path, monkeypatch):
    monkeypatch.setattr("ddev.utils.github_async.AsyncGitHubClient", lambda token, rate_limiter=None, **kwargs: client)
    monkeypatch.setattr(dispatcher_module, "TaskTestGatherer", ObservingGatherer)
    job = make_job()
    mock_job_result(client, job, "success")
    sink = RecordingSink()
    stream = StringIO()
    console_handler = logging.StreamHandler(stream)
    console_handler.setFormatter(console_formatter(hidden_fields=console_hidden_fields() | PROTECTED_RUN_FIELDS))
    monitoring = MonitoringRuntime(
        console_handler=console_handler,
        metrics_sink=sink,
        metrics_tag_projector=projector_for("batch_id", "tag", "component"),
    )
    monitoring.set_run_fields(**run_fields(CONTEXT))

    dispatcher = build_dispatcher(
        batches=[make_batch(job)],
        run=CONTEXT,
        config=DispatcherConfig(grace_period_seconds=0.1, global_timeout_seconds=5),
        token="test-token",
        artifacts_path=tmp_path / "artifacts",
        output_path=tmp_path / "results",
        monitoring=monitoring,
    )

    dispatcher.run()

    assert sink.records
    observed = sink.records_named("observed")
    assert observed
    for record in observed:
        assert record.tags["batch_id"] == record.tags["tag"]
        assert record.tags["component"] == "test-gatherer"
    queued = [line for line in stream.getvalue().splitlines() if "Queued planned batches" in line]
    assert len(queued) == 1
    assert "component=dispatcher" in queued[0]
    assert "plan_batch_count=1" in queued[0]


def test_a_monitored_run_carries_message_and_workflow_identity_per_event(client, tmp_path, monkeypatch):
    monkeypatch.setattr("ddev.utils.github_async.AsyncGitHubClient", lambda token, rate_limiter=None, **kwargs: client)
    job = make_job()
    mock_job_result(client, job, "success")
    handler = RecordingJsonHandler()
    monitoring = MonitoringRuntime(console_handler=handler)
    monitoring.set_run_fields(**run_fields(CONTEXT))

    dispatcher = build_dispatcher(
        batches=[make_batch(job)],
        run=CONTEXT,
        config=DispatcherConfig(grace_period_seconds=0.1, global_timeout_seconds=5),
        token="test-token",
        artifacts_path=tmp_path / "artifacts",
        output_path=tmp_path / "results",
        monitoring=monitoring,
    )

    dispatcher.run()
    monitoring.close()

    received = [event for event in handler.events if event["event"] == "Message received"]
    assert {event["message_type"] for event in received} >= {
        "TestBatch",
        "BatchProgressUpdate",
        "UpdatePRComment",
    }
    assert all(event["message_id"] for event in received)
    progress = next(event for event in received if event["message_type"] == "BatchProgressUpdate")
    assert progress["batch_id"] == "batch-01"
    assert progress["run_id"] == 123

    by_event = {event["event"]: event for event in handler.events}
    dispatched = by_event["Batch batch-01 dispatched as workflow run 123"]
    assert dispatched["batch_id"] == "batch-01"
    assert dispatched["run_id"] == 123
    assert dispatched["workflow_url"] == DEFAULT_DISPATCH_HTML_URL
    assert dispatched["batch_integrations"] == ["ntp"]

    completed = by_event["Workflow run 123 completed: success"]
    assert completed["batch_id"] == "batch-01"
    assert completed["run_id"] == 123
    assert completed["workflow_status"] == "completed"
    assert completed["workflow_conclusion"] == "success"

    # The gatherer runs in a worker thread: its logs still carry the batch the message described.
    gathered = by_event["Gathering results for batch batch-01 (jobs=1)"]
    assert gathered["batch_id"] == "batch-01"
    assert gathered["run_id"] == 123
    assert gathered["batch_job_count"] == 1
    assert gathered["batch_integrations"] == ["ntp"]

    comment = [event for event in handler.events if event["event"].startswith("PR comment written for revision")][-1]
    assert comment["message_type"] == "UpdatePRComment"
    assert comment["message_id"]
    assert comment["revision"] > 0
    assert comment["done"] is True
    assert comment["comment_id"] == DEFAULT_COMMENT_ID
    assert comment["published"] is True
    assert "batch_id" not in comment
    assert "batch_integrations" not in comment


@pytest.mark.parametrize(
    ("message", "expected_integrations"),
    [
        pytest.param(make_batch(make_job(target="redis"), batch_id="batch-02"), ["redis"], id="batch"),
        pytest.param(
            BatchProgressUpdate(
                id="progress",
                batch_id="batch-02",
                run_id=123,
                workflow_url=DEFAULT_DISPATCH_HTML_URL,
                state=ExecutionState.RUNNING,
                sequence=1,
            ),
            ["redis"],
            id="progress",
        ),
        pytest.param(
            BatchProgressUpdate(
                id="unplanned-progress",
                batch_id="unplanned-batch",
                run_id=456,
                workflow_url=DEFAULT_DISPATCH_HTML_URL,
                state=ExecutionState.RUNNING,
                sequence=1,
            ),
            None,
            id="unplanned-batch",
        ),
        pytest.param(
            BatchFinished(
                id="finished",
                batch_id="batch-02",
                run_id=123,
                workflow_url=DEFAULT_DISPATCH_HTML_URL,
                status=Status.SUCCESS,
                artifacts_path="artifacts",
            ),
            ["redis"],
            id="finished",
        ),
        pytest.param(
            UpdatePRComment(id="report", revision=1, progress=DispatcherProgress(batches=(), done=True)),
            None,
            id="report",
        ),
    ],
)
def test_message_scope_resolves_integrations_from_the_planned_batch(
    message: BaseMessage, expected_integrations: list[str] | None
):
    context = MonitorContext()
    batches = [make_batch(), make_batch(make_job(target="redis"), batch_id="batch-02")]
    scope = message_scope(context, batches)

    with scope(message):
        assert context.fields.get("batch_integrations") == expected_integrations
