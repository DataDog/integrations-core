# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Tests for the status vocabulary: conclusion mapping and timeout classification."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from ddev.cli.ci.tests.status import (
    TEARDOWN_JOB_TIMEOUT_MINUTES,
    TEST_JOB_TIMEOUT_MINUTES,
    Status,
    batch_commit_status_context,
    batch_status,
    conclusion_to_status,
    final_batch_status,
    has_run,
    has_started_running,
    is_queued,
    job_status,
    timed_out,
)
from ddev.utils.github_async.models import WorkflowJob, WorkflowJobConclusion, WorkflowJobStatus
from tests.cli.ci.tests.helpers import RUNNER_NAME
from tests.helpers.github_async import make_workflow_job
from tests.helpers.monitoring import RecordingJsonHandler, make_monitor

REPO_ROOT = Path(__file__).parents[5]
TEST_BATCH_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test-batch.yml"


def _ran_for(conclusion: WorkflowJobConclusion, minutes: int, *, runner_name: str | None = RUNNER_NAME) -> WorkflowJob:
    """A completed job that spent `minutes` between its timestamps, whether or not it ran."""
    return make_workflow_job(
        conclusion=conclusion,
        runner_name=runner_name,
        started_at="2026-01-01T10:00:00Z",
        completed_at=f"2026-01-01T{10 + minutes // 60:02d}:{minutes % 60:02d}:00Z",
    )


@pytest.mark.parametrize(
    ("job_id", "timeout_minutes"),
    [
        ("test", TEST_JOB_TIMEOUT_MINUTES),
        ("test_fork", TEST_JOB_TIMEOUT_MINUTES),
        ("teardown", TEARDOWN_JOB_TIMEOUT_MINUTES),
    ],
)
def test_the_workflow_jobs_use_the_timeout_constants(job_id: str, timeout_minutes: int):
    """The constants classify timeout stops, so the workflow's own limits must not drift from them."""
    workflow = yaml.safe_load(TEST_BATCH_WORKFLOW.read_text(encoding="utf-8"))
    assert workflow["jobs"][job_id]["timeout-minutes"] == timeout_minutes


@pytest.mark.parametrize(
    ("job_id", "step_name"),
    [("setup", "Mark the batch pending"), ("teardown", "Settle the batch's result")],
)
def test_batch_commit_status_context_matches_workflow(job_id: str, step_name: str):
    workflow = yaml.safe_load(TEST_BATCH_WORKFLOW.read_text(encoding="utf-8"))
    step = next(step for step in workflow["jobs"][job_id]["steps"] if step.get("name") == step_name)
    pr_format = batch_commit_status_context("{0}", pr_number=1, context="{unused}")
    other_format = batch_commit_status_context("{1}", pr_number=None, context="{0}")
    expected = (
        "${{ inputs.pr_number != '' && "
        f"format('{pr_format}', inputs.batch_id) || format('{other_format}', inputs.context, inputs.batch_id)"
        " }}"
    )

    assert " ".join(step["env"]["STATUS_CONTEXT"].split()) == expected


@pytest.mark.parametrize(
    ("conclusion", "expected"),
    [
        ("success", Status.SUCCESS),
        ("skipped", Status.SKIPPED),
        ("failure", Status.FAILURE),
        ("cancelled", Status.CANCELLED),
        ("timed_out", Status.FAILURE),
        ("action_required", Status.FAILURE),
        ("neutral", Status.FAILURE),
        (None, Status.FAILURE),
    ],
)
def test_conclusion_to_status(conclusion: str | None, expected: Status):
    result = conclusion_to_status(conclusion)
    assert result is expected
    assert isinstance(result, Status)


@pytest.mark.parametrize(
    ("status", "conclusion", "runner_name", "queued", "started", "ran"),
    [
        pytest.param(WorkflowJobStatus.QUEUED, None, None, True, False, False, id="queued"),
        pytest.param(WorkflowJobStatus.WAITING, None, None, True, False, False, id="waiting"),
        pytest.param(WorkflowJobStatus.PENDING, None, None, True, False, False, id="pending"),
        pytest.param(WorkflowJobStatus.REQUESTED, None, None, False, False, False, id="requested"),
        pytest.param(WorkflowJobStatus.IN_PROGRESS, None, RUNNER_NAME, False, True, False, id="in-progress"),
        pytest.param(
            WorkflowJobStatus.COMPLETED, WorkflowJobConclusion.SUCCESS, RUNNER_NAME, False, True, True, id="success"
        ),
        pytest.param(
            WorkflowJobStatus.COMPLETED, WorkflowJobConclusion.FAILURE, RUNNER_NAME, False, True, True, id="failure"
        ),
        pytest.param(
            WorkflowJobStatus.COMPLETED,
            WorkflowJobConclusion.CANCELLED,
            RUNNER_NAME,
            False,
            True,
            True,
            id="ran-then-cancelled",
        ),
        # Skipped jobs and jobs cancelled while queued were never picked up by a runner.
        pytest.param(
            WorkflowJobStatus.COMPLETED, WorkflowJobConclusion.SKIPPED, None, False, False, False, id="skipped"
        ),
        pytest.param(
            WorkflowJobStatus.COMPLETED,
            WorkflowJobConclusion.CANCELLED,
            None,
            False,
            False,
            False,
            id="cancelled-while-queued",
        ),
    ],
)
def test_a_jobs_state_on_a_runner(
    status: WorkflowJobStatus,
    conclusion: WorkflowJobConclusion | None,
    runner_name: str | None,
    queued: bool,
    started: bool,
    ran: bool,
):
    """Only a job a runner was assigned to has timing worth measuring; `requested` is not a wait."""
    job = make_workflow_job(status=status, conclusion=conclusion, runner_name=runner_name)

    assert (is_queued(job), has_started_running(job), has_run(job)) == (queued, started, ran)


@pytest.mark.parametrize(
    ("conclusion", "runner_name", "minutes", "expected_timed_out", "expected_status"),
    [
        pytest.param(
            WorkflowJobConclusion.CANCELLED,
            RUNNER_NAME,
            TEST_JOB_TIMEOUT_MINUTES,
            True,
            Status.FAILURE,
            id="ran-to-the-limit",
        ),
        pytest.param(
            WorkflowJobConclusion.CANCELLED,
            RUNNER_NAME,
            TEST_JOB_TIMEOUT_MINUTES + 1,
            True,
            Status.FAILURE,
            id="ran-past-the-limit",
        ),
        pytest.param(
            WorkflowJobConclusion.CANCELLED,
            RUNNER_NAME,
            TEST_JOB_TIMEOUT_MINUTES - 1,
            False,
            Status.CANCELLED,
            id="ran-short-of-the-limit",
        ),
        pytest.param(
            WorkflowJobConclusion.CANCELLED, None, 4 * 60, False, Status.CANCELLED, id="cancelled-while-queued"
        ),
        pytest.param(WorkflowJobConclusion.TIMED_OUT, None, 0, True, Status.FAILURE, id="concluded-timed-out"),
    ],
)
def test_job_status_from_timeout_evidence(
    conclusion: WorkflowJobConclusion,
    runner_name: str | None,
    minutes: int,
    expected_timed_out: bool,
    expected_status: Status,
):
    """GitHub reports a timeout stop as `cancelled`, so the evidence decides: a run to the limit
    is a timeout, a shorter one was cancelled, and a queued job never ran either way."""
    job = _ran_for(conclusion, minutes, runner_name=runner_name)
    assert timed_out(job) is expected_timed_out
    assert job_status(job) is expected_status


@pytest.mark.parametrize(
    ("conclusion", "timeout_stop", "expected"),
    [
        pytest.param("cancelled", False, Status.CANCELLED, id="genuine-cancellation"),
        pytest.param("cancelled", True, Status.FAILURE, id="timeout-cancellation"),
        pytest.param("failure", True, Status.FAILURE, id="failed-run"),
        pytest.param("success", False, Status.SUCCESS, id="successful-run"),
    ],
)
def test_batch_status(conclusion: str, timeout_stop: bool, expected: Status):
    """Only a detected timeout reclassifies a cancelled run; every other conclusion stands."""
    jobs = [_ran_for(WorkflowJobConclusion.CANCELLED, TEST_JOB_TIMEOUT_MINUTES)] if timeout_stop else []
    assert batch_status(conclusion, jobs) is expected


LINUX_TEST_JOB = "ddev on Linux (default)"
WINDOWS_TEST_JOB = "ddev on Windows (default)"


@dataclass(frozen=True)
class BatchStatusScenario:
    setup: str = "success"
    second_test: str | None = "success"
    teardown: str = "failure"
    teardown_minutes: int = 1
    teardown_runner: str | None = RUNNER_NAME
    run_conclusion: str = "failure"
    run_attempt: int | None = 2
    second_test_attempt: int | None = None
    second_test_status: WorkflowJobStatus = WorkflowJobStatus.COMPLETED
    extra_jobs: tuple[WorkflowJob, ...] = ()
    test_job_names: frozenset[str] = frozenset({LINUX_TEST_JOB, WINDOWS_TEST_JOB})


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        pytest.param(BatchStatusScenario(), Status.SUCCESS, id="teardown-only"),
        pytest.param(
            BatchStatusScenario(run_conclusion="cancelled", teardown="cancelled", teardown_minutes=5),
            Status.SUCCESS,
            id="teardown-timed-out",
        ),
        pytest.param(
            BatchStatusScenario(run_conclusion="cancelled", teardown="cancelled", teardown_minutes=4),
            Status.CANCELLED,
            id="teardown-cancelled-before-timeout",
        ),
        pytest.param(
            BatchStatusScenario(
                run_conclusion="cancelled", teardown="cancelled", teardown_minutes=5, teardown_runner=None
            ),
            Status.CANCELLED,
            id="teardown-cancelled-while-queued",
        ),
        pytest.param(
            BatchStatusScenario(run_conclusion="failure", teardown="cancelled", teardown_minutes=5),
            Status.FAILURE,
            id="run-failed-teardown-timed-out",
        ),
        pytest.param(
            BatchStatusScenario(run_conclusion="cancelled", teardown="failure"),
            Status.CANCELLED,
            id="run-cancelled-teardown-failed",
        ),
        pytest.param(BatchStatusScenario(second_test="failure", teardown="success"), Status.FAILURE, id="test-failed"),
        pytest.param(BatchStatusScenario(second_test="failure"), Status.FAILURE, id="test-and-teardown-failed"),
        pytest.param(
            BatchStatusScenario(setup="failure", second_test="skipped", teardown="skipped"),
            Status.FAILURE,
            id="setup-failed",
        ),
        pytest.param(BatchStatusScenario(setup="cancelled"), Status.FAILURE, id="setup-cancelled"),
        pytest.param(BatchStatusScenario(second_test="skipped"), Status.FAILURE, id="planned-test-skipped"),
        pytest.param(BatchStatusScenario(second_test=None), Status.FAILURE, id="planned-test-missing"),
        pytest.param(
            BatchStatusScenario(second_test_attempt=1), Status.FAILURE, id="planned-test-from-earlier-attempt"
        ),
        pytest.param(BatchStatusScenario(run_attempt=None), Status.FAILURE, id="missing-run-attempt"),
        # A success conclusion on a job still in progress is not final evidence.
        pytest.param(
            BatchStatusScenario(second_test_status=WorkflowJobStatus.IN_PROGRESS),
            Status.FAILURE,
            id="test-not-completed",
        ),
        pytest.param(
            BatchStatusScenario(
                extra_jobs=(
                    make_workflow_job(id=6, name="extra-test", conclusion=WorkflowJobConclusion.FAILURE, run_attempt=2),
                )
            ),
            Status.FAILURE,
            id="unplanned-test-failed",
        ),
        pytest.param(BatchStatusScenario(test_job_names=frozenset()), Status.FAILURE, id="empty-test-plan"),
    ],
)
def test_final_batch_status(scenario: BatchStatusScenario, expected: Status):
    observations = {
        "setup": scenario.setup,
        LINUX_TEST_JOB: "skipped" if scenario.setup == "failure" else "success",
        WINDOWS_TEST_JOB: scenario.second_test,
        "matrix.name": "skipped",
    }
    jobs = [
        make_workflow_job(
            id=index,
            name=name,
            conclusion=WorkflowJobConclusion(conclusion),
            run_attempt=(scenario.second_test_attempt or scenario.run_attempt)
            if name == WINDOWS_TEST_JOB
            else scenario.run_attempt,
            status=scenario.second_test_status if name == WINDOWS_TEST_JOB else WorkflowJobStatus.COMPLETED,
        )
        for index, (name, conclusion) in enumerate(observations.items(), start=1)
        if conclusion is not None
    ]
    jobs.append(
        make_workflow_job(
            id=5,
            name="teardown",
            conclusion=WorkflowJobConclusion(scenario.teardown),
            run_attempt=scenario.run_attempt,
            runner_name=None if scenario.teardown == "skipped" else scenario.teardown_runner,
            started_at="2026-01-01T10:00:00Z",
            completed_at=f"2026-01-01T10:{scenario.teardown_minutes:02d}:00Z",
        )
    )
    jobs.extend(scenario.extra_jobs)
    handler = RecordingJsonHandler()
    logger = make_monitor("test-runner", handler=handler).logger

    status, _ = final_batch_status(
        scenario.run_conclusion,
        jobs,
        batch_id="batch-01",
        run_attempt=scenario.run_attempt,
        test_job_names=scenario.test_job_names,
        logger=logger,
    )

    assert status is expected
    if expected is Status.SUCCESS:
        [warning] = handler.events
        assert warning["level"] == "warning"
        outcome = "timed out" if scenario.run_conclusion == "cancelled" else "failed"
        assert warning["event"] == f"Batch batch-01 (run 123) passed its tests, but teardown job 5 {outcome}"
        assert (warning["batch_id"], warning["run_id"], warning["job_id"]) == ("batch-01", 123, 5)
    else:
        assert not handler.events
